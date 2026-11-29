export async function openReviewInVlc(review) {
  try {
    const response = await fetch('/api/review-vlc', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(review),
      signal: AbortSignal.timeout(15000),
    });
    const result = await response.json();
    return response.ok && result.status === 'VLC_OPENED'
      ? '已送交本機 VLC。' : (result.message ?? '無法開啟 VLC，可先下載 MP4。');
  } catch {
    return '無法確認 VLC 是否開啟，可先查看本機播放器。';
  }
}
