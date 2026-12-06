"""Subprocess launch policy for Clapperboard automation."""
from __future__ import annotations

import os
import subprocess
import sys
from hashlib import sha256
from ntpath import basename, normcase

BLENDER_BACKGROUND = "--background"


def options(*, group: bool = False) -> dict:
    if sys.platform == "win32":
        # A detached console program can allocate a visible console for its children.
        flags = subprocess.CREATE_NO_WINDOW
        if group:
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP
        return {"creationflags": flags}
    return {"start_new_session": True} if group else {}


def method(*, group: bool = False) -> str:
    if sys.platform == "win32":
        return "CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP" if group else "CREATE_NO_WINDOW"
    return "new session" if group else "inherited session"


def is_blender(executable, blender=None) -> bool:
    exe = os.fspath(executable)
    return basename(exe).lower() in {"blender", "blender.exe"} or (
        blender is not None and normcase(exe) == normcase(blender))


def command(argv, *, blender: str | None = None) -> list:
    argv = list(argv)
    if not is_blender(argv[0], blender):
        return argv
    args = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    if "-b" not in args and BLENDER_BACKGROUND not in args:
        argv.insert(1, BLENDER_BACKGROUND)
    return argv


def _blender_environment(env: dict | None) -> dict:
    child_env = dict(os.environ if env is None else env)
    if sys.platform == "win32":
        # Cycles device discovery can launch an NGX bootstrap batch even in background mode.
        child_env["__NGX_DISABLE_UPDATER"] = "1"
    return child_env


def blender_options(*, env: dict | None = None) -> dict:
    return {"env": _blender_environment(env), **options()}


def environment(env: dict | None = None) -> dict:
    # Work entry scripts and render supervisors pass this environment to Blender.
    return _blender_environment(env) | {"CLAPPERBOARD_BLENDER_BACKGROUND_ARG": BLENDER_BACKGROUND}


# The launch-only changes preserve the rendered output. Accept these exact prior
# source revisions for existing takes so their cache keys and review stay valid.
# The first hash identifies the current source (LF). Prior hashes cover LF and CRLF.
_RENDER_SOURCE_UPGRADES = {
    "storyboard_renderer.py": (
        # Unaffected takes retain their original pins. Affected shots require a new state pin.
        "7262fd2f6fcda3ba151f5c7dd8c192956e79eabf347722b9d67912f5a2b0f8d6",
        ("478468c6cfd7377d075ca990fea8020851fd854119439ffbc6a24deed3eea0f9",
         "0a76df1197259f9113997d76262a7f5c099997e8e512ce26c6d7cbcda7c7f29d",
         "acdb428e5e1ea88944d6b3119f96c24048593a9233277c2a5673eae507eb0aca",
         "3557ea87d2c8dfde75f1d96eae22dd0366ab5697b90e525fd4e0999bd187d080",
         "ec832764cd547223311232994fda4b5a4948ed95cabd8dc73526a9ee0ee00876",
         "3eb23299aa05dae76d64efce1c0da3dfe2171d19617aed8c327f5f6ef3d10d40",
         "d761fe352270c116e9b4b58948e996a786f655cbd51c5a5e8825afc5f9617bde",
         "ae5869a78f74f6046fa4476d9c2a4b1f6258c41d5d525f8e9fef33217948df5c",
         "9f18a6c7f0cbee4c2e3db8e2dd11c591ecb62be229f6609e0792b6ae64ed470f",
         "5dabf3b09736ba5c59319969c24b08f82efd2ffb5abdf338d145a50cf90e9dd5",
         "f67bae9c438f8bd0244aa4630faef916c4316908201d5dcb8d2464bd68ae2aa1",
         "51b3dc0ea23c6e12b106988e039c0c4160f87ffb0065c51659a8f1403ffbda31",
         "97239485dc93e4a8b80ccb1238531195046da9e17699496572d720ff141161e4",
         "4c4f942bc4ece6a57df7adb59125435bd16a9790d776a92462fc15d3427b34",
         "fefce263bfe194a9ffccb2de99ca82e9715c05639d1e9b7364edcb747d6a6a76",
         "362733787753f65ca6f383979f67eaa0351f7b011b687852fdd2333241e3a8c8",
         "ce5dbb07506fc65a3e754ae69086ad44a74abdf337c6d595b2e9b688bb9c2ad4",
         "0ab81acc40884950b8c41acc9b46edaa96194bfc4718f34623dc8f4e9d74b29d",
         "69fe15ad5b46f108e9c4930f01328830d586851e38ac105c663bb413d313d37b",
         "a7084909f0487bc96ee74a26d7dec64125a69573320fec6c7ff6bf3ee40f3925",
         "03ab94576eaee4e6adfd11d00359edcf9efb537931ab6fb9f47680c557abccae"),
    ),
    "object_continuity.py": (
        "f5c5b1ab87d921d35cbb64344c34341e3b745597004585cfe45b4286ccd2d8ad",
        ("927023e838960b53032be8789c3d3e217e02665dea67ab63916f314ca7ab5e5c",
         "776204b61a8a462e6d30edb5854eb0f1725c3920243b5b46d5d1df92d00248e6",
         "9c73e959913b3f506b7de46089bd7dd46f89e41c6abb8952cd3e71c18f37fc57",
         "81837683194076d548ea77ba13f19cb7f669c08fc9f05360acfc2a6bd11887c2",
         "74000e84641982b90bf46f322dbe6495226c8bae41f377703676f7a39aa2540e",
         "9d36c10b9a3d4ca8c78d95351915d6981633b359c5dea44325c4713740df37ba"),
    ),
    "render_quality.py": (
        "784ef561daa0fc6d55a1a4c7226518d3d41d8790a95bdf8bce8a57b2acaee202",
        ("27b59bcd272eeebfdf23a7829f71f4b54969b7e60a45a218ca62734b3161532a",
         "784ef561daa0fc6d55a1a4c7226518d3d41d8790a95bdf8bce8a57b2acaee202",
         "c97b72bb55de5b3cfa06a1c70ec0ee27f99bd28a14774d672db066ef8747a537",
         "d2613b9d5c5a772f5b7b72494eff02c935519ca5303b5289f2b4f76b449bb6ac",
         "4e443706fefbe3d7aedbaac3c496f12caee4bb72f5207f44962a61eac9a2f6ee",
         "9d41ecfcbdac564272e93b2981b9216367731d38fd869ecb808ec5b8214dc53d",
         "8e0159699da8c75c518270c51512566ce38611c56a79aa0e4af59536de1538b4",
         "c9399910ec7157b896d26f8dbf6231c8e9f1f5f9d3855b009ebe71a88b47eb40",
         "957509014e616897d630cabd8e20286152fdf551e610ac5e3c97bd1ba5f3e2e6",
         "b19882412c18a06034c16fcb7a0f34a864ab5288ff685517f512ec34b36d4660",
         "be1f65db6f84b2240652604f4cbfc17484e440a75c19e392959fd716bd52ce49",
         "66fa050a033894ffbb6098a48783e7f48a86b822943da1ef82c2706bb4a9143b",
         "ce96288e5ad263d4bca4f85d86a90f3cb347ad86fdaba4ce83431db09eec90d8",
         "a2e0c443ffae9eaeb029d7170ff3dcc10479fc8941c74525bee0279dff76f983",
         "1314b0c7df240011823ed18409cf19b2be802566f7e303d65591f0aafb64d26c",
         "f3b6f9e0e44987cbe98a8c78c7ce798548bf3e1fe6d44f6a635f72ad6a3646db"),
    ),
}


def render_source_hash(path, pinned: str | None = None) -> str:
    raw = path.read_bytes()
    current, prior = _RENDER_SOURCE_UPGRADES[path.name]
    if pinned in prior and sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == current:
        return pinned
    return sha256(raw).hexdigest()
