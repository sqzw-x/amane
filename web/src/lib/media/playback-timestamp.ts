/**
 * 播放位置格式化为评论时间戳, 与评论正文中可跳转的时间戳同形 (`mm:ss`, 满一小时才带小时).
 *
 * 向下取整: 该时间戳用于回到当前正在播放的这一秒. 移出播放器, 使播放器不经由对它的引用拖入评论相关模块.
 */
export function formatPlaybackTimestamp(seconds: number): string {
  const total = Math.max(Math.floor(seconds), 0);
  const mm = String(Math.floor(total / 60) % 60).padStart(2, "0");
  const ss = String(total % 60).padStart(2, "0");
  const hours = Math.floor(total / 3600);
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}
