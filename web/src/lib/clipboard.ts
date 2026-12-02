/**
 * 复制文本, 返回是否成功.
 *
 * `navigator.clipboard` 只在安全上下文 (HTTPS 或 localhost) 中存在: 经局域网地址访问时它是 undefined,
 * 直接调用会抛错, 而用户看到的只是「复制失败」. 因此退回受拷贝手势约束的 `execCommand("copy")` —— 它已废弃,
 * 但在 http 页面上是唯一可用的写入方式; 两者都不可用时返回 false, 由调用方给出失败提示.
 */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard != null && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 权限被拒 (非用户手势、浏览器策略) 时仍可尝试退路.
    }
  }
  return copyWithSelection(text);
}

/** 把文本放进一个不可见的只读输入框并选中, 执行拷贝命令后还原焦点与选区. */
function copyWithSelection(text: string): boolean {
  const previousFocus = document.activeElement;
  const previousRange =
    window.getSelection()?.rangeCount === 0 ? null : (window.getSelection()?.getRangeAt(0) ?? null);
  const holder = document.createElement("textarea");
  holder.value = text;
  holder.setAttribute("readonly", "");
  holder.setAttribute("aria-hidden", "true");
  // 必须留在文档流内: 脱离文档的元素无法被选中, 拷贝命令拿到的是空内容.
  holder.style.position = "fixed";
  holder.style.top = "0";
  holder.style.left = "0";
  holder.style.opacity = "0";
  holder.style.pointerEvents = "none";
  document.body.appendChild(holder);
  let copied = false;
  try {
    holder.select();
    holder.setSelectionRange(0, text.length);
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  } finally {
    holder.remove();
    // 选区与焦点回到原处: 复制不应改变用户正在编辑的位置 (评论输入框等).
    if (previousFocus instanceof HTMLElement) {
      previousFocus.focus({ preventScroll: true });
    }
    if (previousRange != null) {
      window.getSelection()?.removeAllRanges();
      window.getSelection()?.addRange(previousRange);
    }
  }
  return copied;
}
