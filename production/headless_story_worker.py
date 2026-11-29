"""One guarded serial-queue pass for an EXISTING submitted operation's terminal finish.
No enqueue, submission, GPU, publishing, HTTP server, or implicit polling.
"""
import argparse
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import socket
import sqlite3
from types import SimpleNamespace
from uuid import UUID

from production.execution_phase import production_hold
from production.story_queue import StoryQueue
from production.story_runs import StoryRuns
from vision_batches import vision_worker_lock


def rw(path):
    resolved=path.resolve(strict=True)
    if not path.is_absolute() or resolved!=path or not resolved.is_file(): raise ValueError('Unexpected database path')
    return sqlite3.connect(resolved.as_uri()+'?mode=rw',uri=True,timeout=0)


def upstream_evidence(db, run):
    """Recover a lagging parent only from its original current, already saved cut."""
    from content_index import digest_json
    from story_cut import CutReceipts
    from job_queue import COMFY_NAMESPACE
    import re

    source, cut = run['story_operation_id'], run['cut_operation_id']
    if not source or not cut or not re.fullmatch('[a-f0-9]{64}', run.get('source_sha256', '')): return False
    head = CutReceipts.latest(db, source)
    if not head or head['operation_id'] != cut: return False
    row = db.execute('SELECT request_sha256,receipt FROM story_cuts_v1 WHERE operation_id=?',(cut,)).fetchone()
    saved = json.loads(row['receipt']); report = saved['preflight']; selected = saved['selected']
    payload = {k:saved[k] for k in ('operation_id','story_operation_id','selected','replaces')}
    if (digest_json(payload) != row['request_sha256'] or saved['operation_id'] != cut or saved['story_operation_id'] != source
            or saved['revision'] != head['revision'] or saved['replaces'] is not None or saved['status'] != 'SAVED'
            or report['status'] != 'CUT_READY' or report['story_operation_id'] != source or report['story_sha256'] != run['source_sha256']
            or not selected or not len(selected) == len(run['shots']) == len(report['shots']) == report['shots_ready']): return False
    seen=set()
    for n,(shot,sel,proof) in enumerate(zip(run['shots'], selected, report['shots'], strict=True),1):
        op, provider = sel['operation_id'], sel['provider_job_id']
        if (not op or not provider or op in seen or provider in seen or op==provider or (shot['shot'],sel['shot'],proof['shot']) != (n,n,n)
                or (shot['operation_id'],proof['operation_id'],proof['provider_job_id']) != (op,op,provider)
                or shot.get('provider_job_id',provider) != provider or proof['status'] != 'READY'): return False
        seen.update((op,provider)); sha=proof['source_sha256']
        if not re.fullmatch('[a-f0-9]{64}',sha) or proof['provider_evidence_sha256'] != sha:return False
        matches=db.execute('''SELECT v.receipt_json FROM production_queue_v1 q JOIN node_dispatch_v1 n ON n.job_id=q.operation_id
            JOIN verified_artifacts_v1 v ON v.provider_job_id=n.provider_job_id WHERE q.operation_id=? AND n.provider_job_id=?
            AND n.namespace=? AND n.status='SUCCEEDED' AND n.evidence_sha256=? AND q.status IN ('COMPLETED','ARCHIVED')
            AND json_extract(q.snapshot,'$.story_operation_id')=? AND json_extract(q.snapshot,'$.story_trial.number')=?
            AND json_extract(q.snapshot,'$.story_trial.source_sha256')=?''',(op,provider,COMFY_NAMESPACE,sha,source,n,run['source_sha256'])).fetchall()
        if len(matches)!=1:return False
        clip=json.loads(matches[0][0]);
        if (clip.get('provider_job_id'),clip.get('sha256'),clip.get('full_decode'))!=(provider,sha,'PASS'):return False
    return True


def tick(root, host_db, port, op=None, *, run_production=False):
    if op is not None: op=str(UUID(op))
    root=root.resolve(strict=True)
    if h:=production_hold(root,work_id=op): return h
    if not (1<=port<=65535): raise ValueError('Invalid configured Studio port')
    with ExitStack() as stack:
        # An incumbent Studio on the configured port vetoes a pass even when its queue is idle.
        # Bind without listen/connect; not proof of old writers on other ports or other hosts.
        guard=stack.enter_context(socket.socket(socket.AF_INET,socket.SOCK_STREAM));guard.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        try: guard.bind(('127.0.0.1',port))
        except OSError: return {'status':'HOST_PORT_UNAVAILABLE'}
        folder=root/'story-queue'; queue_lock=folder.resolve(strict=True)
        if queue_lock!=folder: raise ValueError('Redirected queue lock directory')
        if not stack.enter_context(vision_worker_lock(queue_lock)): return {'status':'QUEUE_WRITER_BUSY'}
        # A receipt-only callback. Never call a transport or a model under these short locks.
        # Order: managed producer -> source/receipt -> host (consistent with recovery).
        managed=stack.enter_context(closing(rw(root/'auto_production.sqlite3'))); managed.execute('BEGIN IMMEDIATE')
        setting=managed.execute('SELECT paused FROM managed_schedule_config_v1 WHERE id=1').fetchone()
        if setting!=(0,): return {'status':'SCHEDULE_PAUSED_OR_UNKNOWN'}
        db=stack.enter_context(closing(rw(root/'receipts.sqlite3')));db.execute('BEGIN IMMEDIATE');db.row_factory=sqlite3.Row
        host=stack.enter_context(closing(rw(host_db)));host.execute('BEGIN IMMEDIATE')
        if host.execute('SELECT 1 FROM host_control WHERE paused=1').fetchone():return {'status':'HOST_PAUSED'}
        tables={x[0] for x in host.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for table in ('host_active','host_emergency_hold','host_retained_stage'):
            if table=='host_active' or table in tables:
                if host.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone(): return {'status':'HOST_HELD'}
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='gpu_operations_v1'").fetchone() and db.execute('SELECT 1 FROM gpu_operations_v1 WHERE is_active=1 LIMIT 1').fetchone(): return {'status':'RECEIPT_LEASE_HELD'}
        discovering = op is None
        if discovering:
            from production.managed_scheduler import get_window_phase
            managed.row_factory=sqlite3.Row
            cfg=managed.execute('SELECT * FROM managed_schedule_config_v1 WHERE id=1').fetchone()
            if cfg['autonomous_enabled'] != 1: return {'status':'AUTONOMY_DISABLED'}
            if get_window_phase(dict(cfg)) != 'PRODUCTION_WINDOW': return {'status':'OUTSIDE_WINDOW'}
            if run_production:
                return production_pass(root, host_db, db, host, managed)
            # Oldest unresolved bound submission owns the lane. Never jump an unknown child.
            head=db.execute('''SELECT q.id FROM story_queue_works_v1 q
                LEFT JOIN story_runs_v1 r ON r.operation_id=q.id
                WHERE q.batch_id IS NOT NULL AND q.status IN ('PREPARING_AUDIO','SUBMITTED','UNKNOWN')
                AND COALESCE(r.status,'') NOT IN ('READY_FOR_DELIVERY','BLOCKED')
                AND NOT EXISTS (
                    SELECT 1 FROM story_finishes_v1 f
                    WHERE q.status='SUBMITTED' AND r.status='WAITING_FOR_HUMAN_REVIEW'
                    AND json_extract(r.receipt,'$.status')=r.status
                    AND json_extract(r.request,'$.operation_id')=q.id
                    AND json_extract(r.receipt,'$.operation_id')=q.id
                    AND f.operation_id=json_extract(r.receipt,'$.finish_operation_id')
                    AND f.operation_id=json_extract(f.result,'$.operation_id')
                    AND json_extract(f.result,'$.cut_operation_id')=json_extract(r.receipt,'$.cut_operation_id')
                    AND f.status IN ('WAITING_FOR_HUMAN_REVIEW','READY_FOR_DELIVERY')
                    AND json_type(f.result,'$.requires_human')='true'
                    AND length(json_extract(f.result,'$.bundle_sha256'))=64
                    AND json_extract(f.result,'$.bundle_sha256') NOT GLOB '*[^a-f0-9]*'
                    AND json_extract(f.result,'$.review_operation_id')=json_extract(r.receipt,'$.preview_review_operation_id')
                    AND json(json_extract(r.receipt,'$.delivery'))=json_set(f.result,'$.status',f.status)
                )
                ORDER BY q.rowid LIMIT 1''').fetchone()
            if head is None: return {'status':'NO_PENDING_RECEIPT'}
            op=str(UUID(head['id']))
        row=db.execute('''SELECT q.id,q.batch_id,q.status,r.status AS run_status,r.request,r.receipt,
            json_extract(r.receipt,'$.finish_operation_id') AS finish_id,f.status AS finish_status,f.result
            FROM story_queue_works_v1 q LEFT JOIN story_runs_v1 r ON r.operation_id=q.id
            LEFT JOIN story_finishes_v1 f ON f.operation_id=json_extract(r.receipt,'$.finish_operation_id') WHERE q.id=?''',(op,)).fetchone()
        if not row or not row['batch_id'] or row['status']!='SUBMITTED': return {'status':'NO_BOUND_SUBMISSION'}
        if h:=production_hold(root,work_id=op,batch_id=row['batch_id']): return h
        if row['run_status'] in ('READY_FOR_DELIVERY','BLOCKED'): return {'status':'ALREADY_TERMINAL'}
        if row['run_status'] not in ('FINISHING','GENERATING_SHOTS') or row['finish_status'] not in ('READY_FOR_DELIVERY','BLOCKED'):return {'status':'RECEIPT_UNRESOLVED'}
        result=json.loads(row['receipt']);request=json.loads(row['request']);finish=json.loads(row['result'])
        if (request.get('operation_id')!=op or result.get('operation_id')!=op or result.get('status')!=row['run_status']
                or not result.get('cut_operation_id') or finish.get('operation_id')!=row['finish_id']
                or finish.get('cut_operation_id')!=result['cut_operation_id'] or finish.get('requires_human')):return {'status':'RECEIPT_UNRESOLVED'}
        if discovering and db.execute('''SELECT 1 FROM story_runs_v1 r
                WHERE r.operation_id!=? AND r.status='WAITING_FOR_HUMAN_REVIEW'
                AND (json_extract(r.receipt,'$.finish_operation_id')=?
                    OR json_extract(r.receipt,'$.cut_operation_id')=?) LIMIT 1''',
                (op,row['finish_id'],result['cut_operation_id'])).fetchone():
            return {'status':'SHARED_REVIEW_DEPENDENCY'}
        if row['run_status']=='GENERATING_SHOTS':
            if not upstream_evidence(db,result): return {'status':'RECEIPT_UNRESOLVED'}
            # The native child request must itself belong to this parent and audio receipt.
            child=db.execute('SELECT request,request_digest FROM story_finishes_v1 WHERE operation_id=?',(row['finish_id'],)).fetchone()
            from content_index import digest_json
            payload=json.loads(child[0]); audio=result.get('audio_receipt_sha256')
            if (digest_json(payload)!=child[1] or payload.get('cut_operation_id')!=result['cut_operation_id'] or not audio
                    or payload.get('audio_receipt_sha256')!=audio or payload.get('audio_dir')!=f'story-runs/{op}/audio'
                    or payload.get('requires_human') or payload.get('automatic_review',False)!=request.get('automatic_review',False)
                    or not payload.get('checks') or (request.get('automatic_review') and payload['checks']!=request.get('quality_checks'))):
                return {'status':'RECEIPT_UNRESOLVED'}
        finish=dict(finish,status=row['finish_status']); runs=SimpleNamespace(finishes=SimpleNamespace(get=lambda i:finish if i==row['finish_id'] else None));updated=False
        def advance(i):
            nonlocal updated
            if i!=op:raise ValueError('Wrong queue operation')
            # Under this adapter only the existing terminal result branch is reachable.
            status=StoryRuns.produce(runs,request,result,None)
            if status!=row['finish_status']:raise ValueError('Unexpected nonterminal action')
            result['status']=status
            updated=db.execute('UPDATE story_runs_v1 SET status=?,receipt=? WHERE operation_id=? AND status=? AND receipt=?',(status,json.dumps(result,ensure_ascii=False),i,row['run_status'],row['receipt'])).rowcount==1
            if not updated: raise ValueError('Original receipt changed')
        runs.advance=advance
        held=StoryQueue.advance_work(SimpleNamespace(data=root),runs,row)
        if not updated:return held or {'status':'HELD'}
        db.commit();return {'status':'RECONCILED','operation_id':op,'finish_id':row['finish_id'],'run_status':result['status']}


def production_pass(root, host_db, db, host, managed):
    """Called with the exclusive Studio port and the native story-queue writer lock."""
    from host_admission import host_database
    from job_queue import JobQueue, PROVIDER_UNRESOLVED
    from threading import Event
    from gpu_guard import GPUResourceGuard
    from comfy_reference import ImageCandidates
    from production.story_finish import StoryFinishes
    from story_cut import CutReceipts
    from vision_batches import VisionBatches

    if host_database().resolve(strict=True) != host_db.resolve(strict=True):
        return {'status':'HOST_LEDGER_MISMATCH'}
    if host.execute('''SELECT 1 FROM host_prompt_attempt a WHERE NOT EXISTS
            (SELECT 1 FROM host_drained_prompt d WHERE d.provider_job_id=a.provider_job_id) LIMIT 1''').fetchone():
        return {'status':'PENDING_HOST_PROMPT'}
    def snapshot():
        return {q[0]: tuple(q[1:]) for q in db.execute('''SELECT q.id,q.status,r.status,r.receipt,q.detail FROM story_queue_works_v1 q
                LEFT JOIN story_runs_v1 r ON r.operation_id=q.id WHERE q.batch_id IS NOT NULL''')}
    before=snapshot()
    if not before: return {'status':'NO_RELEASED_WORK'}
    for row in db.execute('SELECT id,batch_id,status FROM story_queue_works_v1 WHERE batch_id IS NOT NULL'):
        if row['status']=='UNKNOWN' or before[row['id']][1]=='UNKNOWN' or (row['status']=='SUBMITTED' and before[row['id']][1] is None):
            return {'status':'RECEIPT_UNRESOLVED'}
    for table,states in [('node_dispatch_v1',PROVIDER_UNRESOLVED),('comfy_reference_candidates_v1',('UNKNOWN','PROVIDER_QUEUED','RUNNING')),('story_finishes_v1',('UNKNOWN',))]:
        if db.execute(f"SELECT 1 FROM {table} WHERE status IN ({','.join(['?']*len(states))}) LIMIT 1",states).fetchone():
            return {'status':'PROVIDER_RECEIPT_UNRESOLVED'}
    # Native dispatch opens its own SQLite transactions and must acquire real HostAdmission.
    # Keep both process/queue locks until it returns; never hold a DB transaction over it.
    db.rollback(); host.rollback(); managed.rollback()
    if os.environ.get('LS5_HOST_ADMISSION') != '1': return {'status':'HOST_ADMISSION_REQUIRED'}
    jobs=JobQueue((root/'receipts.sqlite3').as_uri())
    guard=GPUResourceGuard(jobs.db_uri)
    candidates=ImageCandidates(guard)
    finishes=StoryFinishes(root,jobs,CutReceipts(jobs),VisionBatches(root))
    runs=StoryRuns(root,jobs,finishes,candidates)
    held=runs.queue._advance_owned(runs,Event())
    if held: return held
    after=snapshot()
    changed=[{'operation_id':i,'queue_status':row[0],'run_status':row[1]} for i,row in after.items() if before.get(i)!=row]
    return {'status':'ADVANCED' if changed else 'NO_STATE_CHANGE','changed':changed}


def host_startup_path():
    return Path(os.environ['LOCALAPPDATA'])/'LS5/host-startup.json'


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--operation',required=True);args=p.parse_args()
    try:
        config=host_startup_path();info=json.loads(config.read_text(encoding='utf-8-sig'))
        root=Path(info['data_dir']); here=Path(__file__).resolve().parents[1]
        if not root.is_absolute() or Path(info['checkout']).resolve(strict=True)!=here or Path(os.environ['LS5_DATA_DIR']).resolve(strict=True)!=root.resolve(strict=True): raise ValueError('Host root mismatch')
        result=tick(root,config.with_name('host-admission.sqlite3'),int(info['studio_port']),args.operation)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError) as e:result={'status':'UNVERIFIED','detail':str(e)}
    print(json.dumps(result));return 0 if result['status'] in ('RECONCILED','ALREADY_TERMINAL') else 1

if __name__=='__main__':raise SystemExit(main())
