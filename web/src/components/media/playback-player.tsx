import { Slider } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import {
  IconChevronRight,
  IconClock,
  IconLink,
  IconMessagePlus,
  IconPlayerPauseFilled,
  IconPlayerPlayFilled,
  IconSun,
  IconVolume,
  IconVolumeOff,
} from "@tabler/icons-react";
import type { ErrorData } from "hls.js";
import "media-chrome/lang/zh-CN.js";
import type {
  MediaController as MediaControllerElement,
  MediaFullscreenButton as MediaFullscreenButtonElement,
} from "media-chrome";
import type {
  MediaChromeMenu as MediaChromeMenuElement,
  MediaPlaybackRateMenuButton as MediaPlaybackRateMenuButtonElement,
} from "media-chrome/menu";
import {
  MediaControlBar,
  MediaController,
  MediaFullscreenButton,
  MediaLoadingIndicator,
  MediaMuteButton,
  MediaPlayButton,
  MediaTimeDisplay,
  MediaTimeRange,
} from "media-chrome/react";
import {
  MediaCaptionsMenu,
  MediaCaptionsMenuButton,
  MediaChromeMenu,
  MediaChromeMenuItem,
  MediaPlaybackRateMenuButton,
} from "media-chrome/react/menu";
import { setLanguage } from "media-chrome/utils/i18n.js";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
} from "react";
import { useTranslation } from "react-i18next";

import type { PlaybackSubtitleItem } from "@/client/types.gen";
import { useLatestRef } from "@/hooks/use-latest-ref";
import i18n from "@/i18n";
import { copyText } from "@/lib/clipboard";
import { formatPlaybackTimestamp } from "@/lib/media/playback-timestamp";
import { shellSystemLevels } from "@/lib/shell";

import classes from "./playback-player.module.css";

const HLS_TYPE = "application/vnd.apple.mpegurl";

/** 左右方向键单次跳转的秒数; 空格暂停、j/l 跳 10 秒由 media-chrome 处理. */
const SEEK_STEP_SECONDS = 5;
/** 上下方向键单次调整音量的幅度, 与音量条的步长一致. */
const VOLUME_STEP = 0.05;
/** 音量提示在最后一次调整后保留的毫秒数. */
const VOLUME_INDICATOR_MS = 900;
/** 按住右键多久之后进入加速 (毫秒). 短于该时长的按键在松开时跳转. */
const HOLD_SEEK_DELAY_MS = 400;
/** 长按期间使用的播放倍速. */
const HOLD_SEEK_RATE = 2;
/**
 * 倍速档位, 由高到低.
 * 菜单按此顺序渲染, 最快的一档位于顶部; media-chrome 自带的倍速菜单固定升序, 因此档位在本组件内列出.
 */
const PLAYBACK_RATES = [2, 1.5, 1.25, 1, 0.75, 0.5];
/** 指针离开倍速按钮后延迟收起菜单的毫秒数, 使指针能够移动到菜单上. */
const HOVER_CLOSE_DELAY_MS = 160;
/** 倍速菜单的 id: 菜单按钮经 `invoketarget` 定位该菜单, 不依赖 media-chrome 自带的倍速菜单. */
const RATE_MENU_ID = "amane-playback-rate-menu";
/** 右键菜单的尺寸下限估算值, 仅用于将菜单限制在播放窗口内; 实际宽度由条目文案决定. */
const CONTEXT_MENU_MIN_WIDTH = 200;
const CONTEXT_MENU_MAX_HEIGHT = 96;
/**
 * 关闭 media-chrome 自带的四个方向键.
 * 自带处理在松开按键时执行且只执行一次: 左右键与「短按跳转、按住加速」冲突, 上下键无法按住连续调节音量.
 */
const ARROW_HOTKEYS_OFF = "noarrowleft noarrowright noarrowup noarrowdown";
/**
 * 音量偏好的存储键.
 *
 * media-chrome 自带一份音量与静音偏好 (`media-chrome-pref-volume` / `-muted`), 两者相互独立并与本播放器的
 * 音量模型冲突, 因此控制器使用 `novolumepref` / `nomutedpref` 关闭自带偏好, 只保留此键. 静音即音量 0,
 * 不单独记录.
 */
const VOLUME_PREF_KEY = "amane-playback-volume";

/** 读取存储的音量; 未存储、损坏或越界时返回满音量. */
function readStoredVolume(): number {
  try {
    // 必须先判断为空: `Number(null)` 为 0, 直接转换会将「没有存储」判断为静音.
    const stored = window.localStorage.getItem(VOLUME_PREF_KEY);
    if (stored == null) {
      return 1;
    }
    const parsed = Number(stored);
    return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1 ? parsed : 1;
  } catch {
    return 1;
  }
}

function writeStoredVolume(volume: number): void {
  try {
    window.localStorage.setItem(VOLUME_PREF_KEY, String(volume));
  } catch {
    // 无痕模式等场景下存储不可用, 音量仅在本次会话内生效.
  }
}

/** 跳转提示的文案: `目标时间 (偏移) / 总长度`. 偏移相对手势起手位置; 总长度未知时省略后半. */
function formatSeekPreview(preview: SeekPreview): string {
  const offset = Math.round(preview.delta);
  const signed = `${offset >= 0 ? "+" : "-"}${Math.abs(offset)}`;
  const target = `${formatPlaybackTimestamp(preview.target)} (${signed})`;
  return preview.total == null ? target : `${target} / ${formatPlaybackTimestamp(preview.total)}`;
}

/**
 * 播放位置的分享地址: 在现有地址上替换 `t` 参数, 其余参数 (来源、流等) 原样保留.
 * 位置不足一秒时不写 `t`: `0` 与缺省等价.
 */
function shareableTimeUrl(seconds: number): string {
  const current = new URL(window.location.href);
  if (Math.floor(seconds) <= 0) {
    current.searchParams.delete("t");
  } else {
    current.searchParams.set("t", String(Math.floor(seconds)));
  }
  return current.toString();
}

// media-chrome 的控制条文案来自其自带语言包, 语言与 i18next 保持一致.
// 该模块随播放器一并懒加载, 因此界面语言切换后需要重新挂载播放器才会生效.
setLanguage(i18n.resolvedLanguage ?? i18n.language);

/** hls.js 致命错误中构成提示文案的字段, 后端没有给出 detail 时使用. */
export type HlsFailure = {
  details: string;
  status: number | null;
  target: string;
};

// 失败地址取自分片或错误数据本身; 两者都缺失时使用播放源地址, 该地址仍属于当前来源.
function hlsFailure(data: ErrorData, href: string): HlsFailure {
  return {
    details: data.details,
    status: data.response?.code ?? null,
    target: data.frag?.url ?? data.url ?? href,
  };
}

function nativeHlsSupported(): boolean {
  if (typeof document === "undefined") {
    return false;
  }
  return document.createElement("video").canPlayType(HLS_TYPE) !== "";
}

function SubtitleTracks({ tracks }: { tracks: PlaybackSubtitleItem[] }) {
  return tracks.map((track, index) => (
    <track
      key={track.id}
      kind="subtitles"
      src={track.href}
      label={track.label}
      srcLang={track.language ?? undefined}
      default={index === 0}
    />
  ));
}

/**
 * 画面的右键菜单.
 *
 * 监听必须挂在控制器上: React 的 `onContextMenu` 不会派发到自定义元素, 控制器收不到回调. 判定与画面的
 * 单击、双击一致: 只有视频与控制器自身响应, 控制条与菜单保留浏览器原生右键菜单.
 */
function useVideoContextMenu(
  controllerRef: RefObject<MediaControllerElement | null>,
  videoRef: RefObject<HTMLVideoElement | null>,
  onOpen: (anchor: ContextMenuAnchor) => void,
) {
  const openRef = useLatestRef(onOpen);
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    const handle = (event: MouseEvent) => {
      const video = videoRef.current;
      const target = event.composedPath()[0];
      if (video == null || (target !== video && target !== controller)) {
        return;
      }
      event.preventDefault();
      openRef.current(contextMenuAnchor(controller, event));
    };
    controller.addEventListener("contextmenu", handle);
    return () => controller.removeEventListener("contextmenu", handle);
  }, [controllerRef, openRef, videoRef]);
}

/** 右键菜单在播放窗口内的点按位置: 相对控制器的坐标, 以及展开的方向. */
type ContextMenuAnchor = {
  left: number;
  top: number;
  /** 下方空间不足时向上展开: 锚点改取底边 (右键的指针位置). */
  upward: boolean;
};

/** 右键菜单在指针处展开; 超出播放窗口的部分限制回窗口内. */
function contextMenuAnchor(
  controller: MediaControllerElement,
  event: MouseEvent,
): ContextMenuAnchor {
  const rect = controller.getBoundingClientRect();
  const left = Math.min(
    event.clientX - rect.left,
    Math.max(rect.width - CONTEXT_MENU_MIN_WIDTH, 0),
  );
  const bottom = event.clientY - rect.top;
  const upward = bottom > rect.height - CONTEXT_MENU_MAX_HEIGHT;
  return {
    left: Math.max(left, 0),
    top: upward ? bottom : Math.min(bottom, Math.max(rect.height - CONTEXT_MENU_MAX_HEIGHT, 0)),
    upward,
  };
}

/**
 * 画面上的右键菜单: 复制当前时间戳、复制带时间参数的分享地址, 以及把当前时间戳直接发成一条评论.
 *
 * 菜单必须位于控制器内部: 控制器的容器带 `overflow: hidden`, 移至控制器外会被裁剪; 全屏时也只有控制器
 * 的子树可见 (Mantine 的 Portal 目标为 `document.body`, 全屏下不可见).
 *
 * 复制的秒数在点按条目时读取, 而非展开菜单时的位置 — 菜单展开期间画面仍在播放.
 *
 * 展开期间在菜单下面放置一层透明遮罩, 菜单之外的点击由遮罩接收: 该点击的目标元素不是视频, 因此画面
 * 不会切换播放/暂停 (画面点击只依据视频与控制器自身), 控制条也不会被误触. 收起判断因此只依据点击目标
 * 是否位于菜单内, 不依赖事件传播次序.
 *
 * 不可寻址的流没有可复制的跳转目标, 复制项与发表评论均禁用.
 *
 * 发表评论在播放器内完成, 不经由评论区: 播放器不渲染评论区, 两者可能不在同一屏; 发出去的内容就是当前
 * 播放进度的时间戳, 与复制项取同一个值.
 *
 * 菜单与遮罩的显隐只由状态决定, 不随控制条的自动隐藏消失 (画面内浮层的统一约定见 docs/dev/frontend.md).
 */
function ContextMenu({
  anchor,
  seekable,
  readSeconds,
  onComment,
  longPressReleaseAt,
  onClose,
}: {
  anchor: ContextMenuAnchor;
  seekable: boolean;
  /** 读取当前播放位置, 在点按条目时调用. */
  readSeconds: () => number;
  /** 把当前时间戳发成一条评论; 没有评论入口的场合 (预告片) 为 null, 该条目不渲染. */
  onComment: ((seconds: number) => void) | null;
  /**
   * 吞掉属于展开菜单那次长按的点击.
   *
   * 触屏暂停时的长按在按住期间展开菜单, 松手后浏览器仍会为这次触摸派发一次 click. 它属于按下那一刻的落点
   * (可能是画面、居中大按钮或控制条), 放行会立刻收起刚展开的菜单, 或在收起的同时改变播放状态.
   *
   * 只吞这一次: 该 click 若始终没有出现 (触摸被系统撤销), 用户随后的第一次单击仍要照常收起菜单, 因此不设
   * 「一直等到被消耗」的标志, 而是由播放器给出这次触摸的结束时刻.
   */
  longPressReleaseAt: RefObject<number | null>;
  /** 收起菜单; 参数为真时将焦点交还播放器 (复制之后焦点位于菜单项上). */
  onClose: (restoreFocus: boolean) => void;
}) {
  const { t } = useTranslation("metadata");

  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handleClick = (event: MouseEvent) => {
      const target = event.target;
      // 菜单内部点击由条目自行收起; 其余任何点击 (包含画面、控制条与页面其它位置) 均收起菜单.
      // 该点击照常生效, 因此点击画面同时会切换播放/暂停.
      if (target instanceof Node && menuRef.current?.contains(target)) {
        return;
      }
      // 展开菜单的那次长按在按住期间就展开了菜单, 松手后浏览器仍会为同一次触摸补发一个 click. 它距触摸
      // 结束只有几毫秒, 而用户另起一次点击至少要等到下一次按下, 按间隔判断即可. 记录读一次即清空: 同一次
      // 长按最多吞掉一个 click; 触摸被系统撤销时根本没有 click, 下一次点击落在窗口之外, 照常收起菜单.
      const releasedAt = longPressReleaseAt.current;
      longPressReleaseAt.current = null;
      if (releasedAt != null && performance.now() - releasedAt <= LONG_PRESS_CLICK_MS) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      onClose(false);
    };
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose(false);
      }
    };
    // 捕获阶段之外另加冒泡阶段: 页面其它层阻止传播时, 菜单不会残留在画面上.
    document.addEventListener("click", handleClick, true);
    document.addEventListener("click", handleClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("click", handleClick, true);
      document.removeEventListener("click", handleClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [onClose, longPressReleaseAt]);

  const copy = async (text: string) => {
    const copied = await copyText(text);
    notifications.show({
      message: copied ? t("detail.playbackCopied") : t("detail.playbackCopyFailed"),
      color: copied ? "blue" : "red",
    });
    onClose(true);
  };

  return (
    <>
      {/* 遮罩覆盖整个播放器: 菜单之外的点击由遮罩接收, 不会落到画面或控制条上; 该点击只用于收起菜单. */}
      <div
        className={classes.contextMenuBackdrop}
        aria-hidden="true"
        onClick={() => onClose(false)}
        onContextMenu={(event) => event.preventDefault()}
      />
      <div
        ref={menuRef}
        className={classes.contextMenu}
        role="menu"
        data-upward={anchor.upward ? "true" : undefined}
        style={{ left: anchor.left, top: anchor.top }}
        // 菜单上的右键不改写点按位置, 同时阻止浏览器原生菜单覆盖显示. 菜单为普通元素, 合成事件正常触发.
        onContextMenu={(event) => event.preventDefault()}
      >
        <button
          type="button"
          role="menuitem"
          className={classes.contextMenuItem}
          disabled={!seekable}
          onClick={() => void copy(formatPlaybackTimestamp(readSeconds()))}
        >
          <IconClock size={16} aria-hidden />
          {t("detail.playbackCopyTimestamp")}
        </button>
        <button
          type="button"
          role="menuitem"
          className={classes.contextMenuItem}
          disabled={!seekable}
          onClick={() => void copy(shareableTimeUrl(readSeconds()))}
        >
          <IconLink size={16} aria-hidden />
          {t("detail.playbackCopyLink")}
        </button>
        {onComment == null ? null : (
          <button
            type="button"
            role="menuitem"
            className={classes.contextMenuItem}
            disabled={!seekable}
            onClick={() => {
              onComment(readSeconds());
              // 与复制项同形: 条目自己收起菜单 (菜单内的点击不经过外层的收起逻辑).
              onClose(true);
            }}
          >
            <IconMessagePlus size={16} aria-hidden />
            {t("detail.playbackCommentTimestamp")}
          </button>
        )}
      </div>
    </>
  );
}

/**
 * 四个方向键.
 *
 * 左右: 跳转在松开按键时执行, 因此短按跳转 `SEEK_STEP_SECONDS` 秒, 长按不跳转. 按住右键超过
 * `HOLD_SEEK_DELAY_MS` 之后将播放倍速提高到 `HOLD_SEEK_RATE`, 倍速按钮同步显示该值. 松开按键、窗口
 * 失焦、切换标签页时恢复用户设定的倍速 — 后两种时机用于覆盖丢失的 keyup.
 *
 * 加速只属于右键: 倒放无法用倍速实现 (`HTMLMediaElement.playbackRate` 不接受非正值), 左键长按因此没有
 * 动作. 加速归属于按下时记录的键, 松开另一个键不打断长按.
 *
 * 上下: 每次 keydown 调整一次音量; 按住时浏览器持续派发 keydown, 因此可以连续调节.
 *
 * 不可寻址的流 (列表给出 `seekable` 为假) 不接管左右键, 避免出现能够按下但无法跳转的操作.
 */
function usePlayerKeys(
  controllerRef: RefObject<MediaControllerElement | null>,
  videoRef: RefObject<HTMLVideoElement | null>,
  seekable: boolean,
  onVolumeStep: (delta: number) => void,
  onSpeedHold: (holding: boolean) => void,
) {
  const holdTimerRef = useRef<number | null>(null);
  const savedRateRef = useRef<number | null>(null);
  // 长按按下的方向键; 为空表示这次按住还没到加速的时机, 松开时按短按处理.
  const heldKeyRef = useRef<"ArrowLeft" | "ArrowRight" | null>(null);

  const releaseHold = useCallback(() => {
    if (holdTimerRef.current != null) {
      window.clearTimeout(holdTimerRef.current);
      holdTimerRef.current = null;
    }
    const video = videoRef.current;
    if (video != null && savedRateRef.current != null) {
      video.playbackRate = savedRateRef.current;
      savedRateRef.current = null;
    }
    heldKeyRef.current = null;
    // 按住加速的标记由键盘长按与触屏长按共用, 键盘松开时同样需要清除.
    onSpeedHold(false);
  }, [onSpeedHold, videoRef]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    window.addEventListener("blur", releaseHold);
    document.addEventListener("visibilitychange", releaseHold);
    // 焦点离开播放器后 keyup 不再派发到控制器, 长按状态必须在此复位; 否则下一次按方向键会被判断为
    // 「已有键按住」而忽略, 该次松开又按短按执行跳转.
    controller.addEventListener("blur", releaseHold);
    return () => {
      window.removeEventListener("blur", releaseHold);
      document.removeEventListener("visibilitychange", releaseHold);
      controller.removeEventListener("blur", releaseHold);
      releaseHold();
    };
  }, [controllerRef, releaseHold]);

  const onKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        onVolumeStep(event.key === "ArrowUp" ? VOLUME_STEP : -VOLUME_STEP);
        return;
      }
      if (!seekable || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) {
        return;
      }
      event.preventDefault();
      // 按住期间浏览器持续派发 keydown; 已经有按下的键时不重新计时, 也不更改归属.
      if (event.repeat || heldKeyRef.current != null) {
        return;
      }
      const key = event.key;
      heldKeyRef.current = key;
      holdTimerRef.current = window.setTimeout(() => {
        holdTimerRef.current = null;
        // 只有右键有长按动作.
        if (heldKeyRef.current !== "ArrowRight") {
          return;
        }
        const held = videoRef.current;
        if (held == null) {
          return;
        }
        savedRateRef.current = held.playbackRate;
        held.playbackRate = Math.max(held.playbackRate, HOLD_SEEK_RATE);
        onSpeedHold(true);
      }, HOLD_SEEK_DELAY_MS);
    },
    [onSpeedHold, onVolumeStep, seekable, videoRef],
  );

  const onKeyUp = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") {
        return;
      }
      // 两个方向键同时按住时, 松开另一个键不改变长按归属.
      if (heldKeyRef.current !== event.key) {
        return;
      }
      const video = videoRef.current;
      // 已经进入加速的长按不跳转; 只有短按才跳.
      const shortPress = holdTimerRef.current != null;
      releaseHold();
      if (!shortPress || video == null) {
        return;
      }
      const offset = event.key === "ArrowRight" ? SEEK_STEP_SECONDS : -SEEK_STEP_SECONDS;
      video.currentTime = Math.max(video.currentTime + offset, 0);
    },
    [releaseHold, videoRef],
  );

  return { onKeyDown, onKeyUp };
}

/** 拖动进度条或音量条期间置位的属性: 手势层与画面点击都不再响应. */
const GESTURES_DISABLED_ATTRIBUTE = "gesturesdisabled";
/** media-chrome 的空闲状态属性: 该属性存在时控制条与进度条淡出 (暂停态除外, 此时保持可见). */
const USER_INACTIVE_ATTRIBUTE = "userinactive";
const MEDIA_PAUSED_ATTRIBUTE = "mediapaused";
/** 本次触摸只用于呼出控制条: 由样式表据此屏蔽控件的指针事件. */
const REVEAL_ATTRIBUTE = "data-amane-reveal";

/** 最近的交互来自指针: 样式表据此不对聚焦的控件绘制焦点环 (键盘交互移除该属性). */
const POINTER_FOCUS_ATTRIBUTE = "data-amane-pointer";
/**
 * 触屏手势进行中设置的属性: 样式表据此隐藏控制条与进度条.
 * 控制条处于隐藏状态时, 指针按下即设置该属性 (触摸会使控制条淡入); 手势结束后保留该属性, 由下一次触摸
 * 的指针按下清除.
 */
const GESTURE_ATTRIBUTE = "data-amane-gesture";
/** 双击的判定窗口 (毫秒). 单击的动作须等过整个窗口, 才能确定没有第二次点击. */
const DOUBLE_CLICK_MS = 250;
/**
 * 暂停态长按展开菜单后, 松开手指到浏览器派发 click 之间的最大间隔 (毫秒).
 * 该 click 属于同一次触摸, 需要吞掉; 用户另起一次点击不会落在这个窗口内.
 */
const LONG_PRESS_CLICK_MS = 400;
/**
 * 触屏长按判断为"按住加速"的时长 (毫秒); 与键盘 `HOLD_SEEK_DELAY_MS` 属于同一条动作.
 * 取值需高于一次点按的时长, 同时避免按住加速的等待过长.
 */
const TOUCH_LONG_PRESS_MS = 300;
/** 触屏手势的起手位移阈值 (像素): 超过它就不再是点按. */
const TOUCH_MOVE_THRESHOLD_PX = 10;
/** 横向滑过整个播放窗口对应的跳转秒数, 以及单次手势的跳转上限. */
const TOUCH_SEEK_SPAN_SECONDS = 120;
const TOUCH_SEEK_MAX_SECONDS = 90;
/** 竖直滑动覆盖音量 (右半屏) 或亮度 (左半屏) 全量程所需的像素数, 向上为增. */
const TOUCH_LEVEL_FULL_SPAN_PX = 220;
/** 亮度下限: 全黑无法恢复, 且没有实际意义. */
const MIN_BRIGHTNESS = 0.2;
/** 调整提示的类型: 音量与亮度共用同一套提示. */
type HudKind = "volume" | "brightness";

/**
 * 跳转提示的内容: 目标位置, 总长度 (未知时为空), 以及相对基准的偏移秒数.
 * 基准是手势起手那一刻的播放位置, 手势期间不随播放前进.
 */
type SeekPreview = {
  target: number;
  total: number | null;
  delta: number;
};

/** 播放/暂停切换: 手势层的双击、画面单击与居中大按钮共用, 三处的判据必须一致. */
function togglePlayback(video: HTMLVideoElement | null): void {
  if (video == null) {
    return;
  }
  if (video.paused) {
    void video.play().catch(() => undefined);
  } else {
    video.pause();
  }
}

/**
 * 全屏前后保持页面的滚动位置.
 *
 * 浏览器在进入全屏时会改写页面的滚动位置, 退出时未必写回 (Chromium 与 WebKit 都出现过这里的回归), 页
 * 面于是停在顶部. 因此进入前记下位置, 退出后写回: 事件里写一次, 下一帧再写一次 —— 浏览器自己的写入落
 * 在退出过程中, 只有晚于它才不会被覆盖.
 *
 * 记下的位置取自用户可见的状态: 全屏期间浏览器写入的值不能作为还原目标, 因此只在非全屏时更新; 指针与
 * 按键事件也一并更新, 覆盖「浏览器先改写滚动位置, 再进入全屏」的次序. 由其它元素发起的全屏不介入.
 */
function useFullscreenScrollRestore(controllerRef: RefObject<MediaControllerElement | null>) {
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    let visibleScroll = window.scrollY;
    // 非空表示这次全屏由本播放器发起, 退出时需要还原.
    let anchor: number | null = null;
    let restoreFrame: number | null = null;

    const rememberScroll = () => {
      if (document.fullscreenElement == null) {
        visibleScroll = window.scrollY;
      }
    };

    const handleFullscreenChange = () => {
      const fullscreen = document.fullscreenElement;
      if (fullscreen != null) {
        anchor = fullscreen === controller ? visibleScroll : null;
        return;
      }
      if (anchor == null) {
        return;
      }
      const top = anchor;
      anchor = null;
      window.scrollTo({ top, behavior: "instant" });
      restoreFrame = window.requestAnimationFrame(() => {
        restoreFrame = null;
        window.scrollTo({ top, behavior: "instant" });
      });
    };

    window.addEventListener("scroll", rememberScroll, true);
    window.addEventListener("pointerdown", rememberScroll, true);
    window.addEventListener("keydown", rememberScroll, true);
    document.addEventListener("fullscreenchange", handleFullscreenChange);
    return () => {
      window.removeEventListener("scroll", rememberScroll, true);
      window.removeEventListener("pointerdown", rememberScroll, true);
      window.removeEventListener("keydown", rememberScroll, true);
      document.removeEventListener("fullscreenchange", handleFullscreenChange);
      if (restoreFrame != null) {
        window.cancelAnimationFrame(restoreFrame);
      }
    };
  }, [controllerRef]);
}

/**
 * 全屏播放时转为横屏.
 *
 * 手机上竖屏全屏会使画面只占中间一条区域, 因此全屏播放需要横屏. 壳内由原生层锁定方向 (见 docs/dev/android.md),
 * 浏览器内只能由页面锁定: Screen Orientation API 仅在全屏期间可锁, 退出全屏时交还系统. 由其它元素发起的
 * 全屏不介入; 没有该 API 的浏览器 (iOS Safari、桌面浏览器) 与锁定失败均静默忽略, 系统旋转仍然生效.
 */
function useFullscreenLandscape(controllerRef: RefObject<MediaControllerElement | null>) {
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }

    const handleFullscreenChange = () => {
      const orientation: ScreenOrientation | undefined = screen.orientation;
      if (orientation == null || typeof orientation.lock !== "function") {
        return;
      }
      if (document.fullscreenElement !== controller) {
        if (typeof orientation.unlock === "function") {
          orientation.unlock();
        }
        return;
      }
      void orientation.lock("landscape").catch(() => undefined);
    };

    document.addEventListener("fullscreenchange", handleFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", handleFullscreenChange);
  }, [controllerRef]);
}

/**
 * 触屏上开始播放即进入全屏.
 *
 * 判据是指针类型: 全屏为横屏, 视口很宽, 依据宽度判断会退回鼠标形态. 请求经全屏按钮发出, 控制器据此同步
 * 自身的全屏状态.
 *
 * 已在全屏时不允许再次请求: 该按钮按 `mediaIsFullscreen` 二选一派发进入与退出两种请求, 全屏中暂停后恢复
 * 播放会被它退出全屏. 两个判据都不允许删除 — `mediaIsFullscreen` 是按钮上的属性, 它与 `fullscreenchange`
 * 的同步存在先后, 未同步时由 `document.fullscreenElement` 补充; WebKit 的元素级全屏只写在属性上, 不进入
 * 该字段. 没有用户手势或内核不支持时这次请求会被拒绝, 内联播放照常.
 *
 * 只负责进入全屏: 横屏由 `useFullscreenLandscape` 在进入全屏后锁定方向.
 */
function useFullscreenOnPlay(
  videoRef: RefObject<HTMLVideoElement | null>,
  fullscreenButtonRef: RefObject<MediaFullscreenButtonElement | null>,
  enabled: boolean,
) {
  useEffect(() => {
    const video = videoRef.current;
    if (!enabled || video == null) {
      return;
    }

    const handlePlay = () => {
      const button = fullscreenButtonRef.current;
      if (button == null || button.mediaIsFullscreen || document.fullscreenElement != null) {
        return;
      }
      // `handleClick` 只从事件里读取指针类型 (决定进入全屏后是否交还焦点), 因此普通事件即可, 不必真的点击.
      button.handleClick(new Event("click"));
    };

    video.addEventListener("play", handlePlay);
    return () => video.removeEventListener("play", handlePlay);
  }, [enabled, fullscreenButtonRef, videoRef]);
}

/**
 * 播放结束即退出全屏.
 *
 * 结束时画面停在最后一帧, 全屏状态下没有退出入口. 退出与进入均经由同一个按钮: 它按 `mediaIsFullscreen`
 * 二选一派发进入与退出请求, 控制器据此同步自身状态; 直接调用 `document.exitFullscreen` 会使按钮属性与
 * DOM 状态不一致.
 *
 * 判据与进入一致: 只在会自动进入全屏的形态下退出, 桌面上的手动全屏不受影响.
 */
function useExitFullscreenOnEnded(
  videoRef: RefObject<HTMLVideoElement | null>,
  fullscreenButtonRef: RefObject<MediaFullscreenButtonElement | null>,
  enabled: boolean,
) {
  useEffect(() => {
    const video = videoRef.current;
    if (!enabled || video == null) {
      return;
    }

    const handleEnded = () => {
      const button = fullscreenButtonRef.current;
      if (button == null || !button.mediaIsFullscreen) {
        return;
      }
      button.handleClick(new Event("click"));
    };

    video.addEventListener("ended", handleEnded);
    return () => video.removeEventListener("ended", handleEnded);
  }, [enabled, fullscreenButtonRef, videoRef]);
}

/**
 * 挂载后立即开始播放.
 *
 * 由点击挂载的播放器 (预告片) 用: 自动播放被浏览器拒绝时保持暂停, 与手动开始播放同形.
 */
function useAutoPlay(videoRef: RefObject<HTMLVideoElement | null>, autoPlay: boolean) {
  useEffect(() => {
    const video = videoRef.current;
    if (!autoPlay || video == null) {
      return;
    }
    void video.play().catch(() => undefined);
  }, [autoPlay, videoRef]);
}

/**
 * 把焦点交还播放器, 同时阻止浏览器为此滚动页面.
 *
 * 播放器在视口中只露出一部分时, 聚焦会使浏览器将播放器完整滚动到视口内 — 收起右键菜单或倍速菜单之后
 * 页面会跳至播放器顶端. 焦点只影响快捷键, 不需要改变滚动位置.
 */
function focusPlayer(controllerRef: RefObject<MediaControllerElement | null>): void {
  controllerRef.current?.focus({ preventScroll: true });
}

/**
 * 触屏手势, 只处理 `pointerType === "touch"`: 鼠标的单击 / 双击 / 右键保持原样.
 *
 * 长按在播放中加速, 在暂停时呼出右键菜单 — 触屏没有右键, 暂停态的长按是它的替代入口. 横滑拖进度; 双击
 * 播放 / 暂停; 竖直滑动调亮度或音量 — 按起手的半屏分派, 左半屏亮度, 右半屏音量. 视频区域因此不把纵向手势
 * 留给页面滚动. 作用对象由调用方决定: 浏览器内是媒体元素音量与画面叠加层, 壳内是系统媒体音量与窗口亮度
 * (见 `readLevel` 与 `handleLevelChange`).
 *
 * 暂停态的长按由本层直接展开右键菜单, 不依赖浏览器派生的 `contextmenu`: 该事件是否出现、何时出现由具体内核
 * 决定, 因此仍在捕获阶段一律拦截, 否则同一次长按会再开一次菜单.
 *
 * 「三个回调」之外 `onOpenMenu` 同样是稳定引用.
 *
 * 各回调与 `readLevel` 必须都是稳定引用: 引用变化会重建监听, 正在进行的手势会中断.
 */
function useTouchGestures(
  controllerRef: RefObject<MediaControllerElement | null>,
  videoRef: RefObject<HTMLVideoElement | null>,
  seekable: boolean,
  onSpeedHold: (holding: boolean) => void,
  onSeekPreview: (preview: SeekPreview | null) => void,
  onLevelChange: (kind: HudKind, value: number) => void,
  readLevel: (kind: HudKind) => number,
  onOpenMenu: (clientX: number, clientY: number) => void,
  onMenuTouchEnd: () => void,
) {
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }

    let pointerId: number | null = null;
    let startX = 0;
    let startY = 0;
    let baseSeconds = 0;
    let deltaSeconds = 0;
    let rateBeforeHold = 1;
    let mode: "idle" | "seek" | "speed" | "level" | "menu" = "idle";
    let levelKind: HudKind = "volume";
    let baseLevel = 0;
    let longPressTimer: number | null = null;
    let lastTapAt = 0;
    let lastPointerType = "mouse";
    let pausedAtStart = false;

    const clearLongPress = () => {
      if (longPressTimer != null) {
        window.clearTimeout(longPressTimer);
        longPressTimer = null;
      }
    };

    /**
     * 拖动进度条 / 音量条期间媒体手势不生效 — 该次拖动由控件处理.
     *
     * 判定不能只在 `pointerdown` 执行一次: 拖动标记在控件的 `pointerdown` 里设置, 而该处理位于冒泡阶段,
     * 晚于捕获阶段的此处; 起手位于进度条上时, 手势层会先接管该次触摸, 再在移动或松开时覆盖控件的那次拖动
     * (拖动期间还会多出一条横滑提示).
     */
    const gesturesDisabled = () => controller.hasAttribute(GESTURES_DISABLED_ATTRIBUTE);

    /**
     * 起手位于进度条上的触摸由控件处理, 本层不接管.
     *
     * 接管会设置 `GESTURE_ATTRIBUTE`, 样式表随之隐藏进度条, 其盒子的尺寸变为 0 — 控件依据自身盒子的尺寸
     * 计算点按位置, 于是拖动与点按均被判断为片头位置.
     *
     * 判定只能依据事件路径: 控件的拖动标记在冒泡阶段设置, 捕获阶段的此刻尚不可读取.
     */
    const startsOnSeekBar = (event: PointerEvent) =>
      event
        .composedPath()
        .some((node) => node instanceof Element && node.localName === "media-time-range");

    const handlePointerDown = (event: PointerEvent) => {
      lastPointerType = event.pointerType;
      // 上一次手势保留的隐藏属性在这里清除: 点按照旧能够呼出控制条 (见 `handlePointerEnd`).
      controller.removeAttribute(GESTURE_ATTRIBUTE);
      if (
        event.pointerType !== "touch" ||
        controller.hasAttribute(GESTURES_DISABLED_ATTRIBUTE) ||
        startsOnSeekBar(event)
      ) {
        return;
      }
      const video = videoRef.current;
      if (video == null) {
        return;
      }
      // 暂停态只剩居中大按钮: 设置该属性会使它在按下的瞬间隐藏、松开时恢复, 表现为闪烁.
      pausedAtStart = video.paused;
      // 播放中的闲置态本就没有控制条, 指针按下即保持隐藏: 触摸带来的活跃态会先使进度条淡入,
      // 等到识别出手势再隐藏会表现为一次闪烁. 控制条此刻可见时不设置该属性, 否则一次点按会使其完全隐藏.
      if (!pausedAtStart && controller.hasAttribute(USER_INACTIVE_ATTRIBUTE)) {
        controller.setAttribute(GESTURE_ATTRIBUTE, "");
      }
      pointerId = event.pointerId;
      startX = event.clientX;
      startY = event.clientY;
      baseSeconds = video.currentTime;
      deltaSeconds = 0;
      mode = "idle";
      clearLongPress();
      longPressTimer = window.setTimeout(() => {
        longPressTimer = null;
        // 指针仍停在原处, 但该次起手可能已被控件判断为拖动 (进度条), 此时不再判断为按住加速.
        if (gesturesDisabled()) {
          return;
        }
        const current = videoRef.current;
        if (current == null) {
          return;
        }
        // 暂停态的长按呼出右键菜单, 加速留给播放态.
        //
        // 菜单在此刻直接展开, 不等浏览器派发 `contextmenu`: 该事件是否出现、何时出现由具体内核决定,
        // 本层已在捕获阶段拦下它, 不能作为入口.
        if (current.paused) {
          mode = "menu";
          onOpenMenu(startX, startY);
          return;
        }
        mode = "speed";
        // 长按同样属于手势: 期间不显示控制条, 否则暂停键与进度条会覆盖画面.
        if (!pausedAtStart) {
          controller.setAttribute(GESTURE_ATTRIBUTE, "");
        }
        rateBeforeHold = current.playbackRate;
        current.playbackRate = HOLD_SEEK_RATE;
        onSpeedHold(true);
      }, TOUCH_LONG_PRESS_MS);
    };

    const handlePointerMove = (event: PointerEvent) => {
      // 加速与已展开的菜单都不再响应移动: 后者展开后本次触摸继续滑动, 不应再出现跳转提示.
      if (event.pointerId !== pointerId || mode === "speed" || mode === "menu") {
        return;
      }
      if (gesturesDisabled()) {
        clearLongPress();
        // 控件接管时同样需要清除本层的标志: 控件的 `pointerdown` 在设置拖动标志的同时隐藏了控制条与进度条,
        // 而该次 `pointerup` 会被跳过 (`pointerId` 已清空), 标志否则不会有人清除.
        controller.removeAttribute(GESTURE_ATTRIBUTE);
        pointerId = null;
        mode = "idle";
        return;
      }
      const dx = event.clientX - startX;
      const dy = event.clientY - startY;
      if (mode === "idle") {
        if (Math.hypot(dx, dy) < TOUCH_MOVE_THRESHOLD_PX) {
          return;
        }
        clearLongPress();
        // 控制条此刻可见时在此处隐藏 (按下即隐藏会使一次点按将其完全隐藏); 已隐藏的控制条在按下时即设置该属性.
        if (!pausedAtStart) {
          controller.setAttribute(GESTURE_ATTRIBUTE, "");
        }
        if (Math.abs(dy) > Math.abs(dx)) {
          // 竖直: 左半屏调整亮度, 右半屏调整音量. 基值在手势起点读取一次, 之后不随状态变化.
          const rect = controller.getBoundingClientRect();
          levelKind = event.clientX < rect.left + rect.width / 2 ? "brightness" : "volume";
          baseLevel = readLevel(levelKind);
          mode = "level";
        } else if (seekable) {
          mode = "seek";
        } else {
          // 不可定位的流 (直播 / 上游不声明) 不提供进度, 该次手势作废.
          pointerId = null;
          return;
        }
      }
      if (mode === "level") {
        const delta = -dy / TOUCH_LEVEL_FULL_SPAN_PX;
        onLevelChange(levelKind, Math.min(Math.max(baseLevel + delta, 0), 1));
        return;
      }
      const span = Math.max(controller.clientWidth, 1);
      const raw = (dx / span) * TOUCH_SEEK_SPAN_SECONDS;
      deltaSeconds = Math.min(Math.max(raw, -TOUCH_SEEK_MAX_SECONDS), TOUCH_SEEK_MAX_SECONDS);
      // 总长度在此处读取: 它随媒体加载出现, 订阅它会使整个播放器重新渲染.
      const live = videoRef.current;
      const total =
        live != null && Number.isFinite(live.duration) && live.duration > 0 ? live.duration : null;
      const target = Math.max(baseSeconds + deltaSeconds, 0);
      // 提示中的目标时间与点按位置一致: 超过总长时按总长显示.
      onSeekPreview({
        target: total == null ? target : Math.min(target, total),
        total,
        delta: deltaSeconds,
      });
    };

    const handlePointerEnd = (event: PointerEvent) => {
      if (event.pointerId !== pointerId) {
        return;
      }
      clearLongPress();
      const video = videoRef.current;
      const ended = mode;
      mode = "idle";
      pointerId = null;
      // 拖动与长按结束后继续隐藏: 松开时弹出控制条是多余的动作; 下一次触摸的指针按下会清除该属性.
      if (ended !== "idle" && !pausedAtStart) {
        controller.setAttribute(GESTURE_ATTRIBUTE, "");
      } else {
        controller.removeAttribute(GESTURE_ATTRIBUTE);
      }
      // 系统撤销该次触摸 (通知栏下拉、系统手势、窗口失焦): 跳转不生效, 也不记录为一次点按 —
      // 否则紧随其后的一次点按会构成双击, 意外切换播放状态.
      if (event.type === "pointercancel") {
        if (ended === "speed" && video != null) {
          video.playbackRate = rateBeforeHold;
        }
        lastTapAt = 0;
        onSpeedHold(false);
        onSeekPreview(null);
        return;
      }
      if (gesturesDisabled()) {
        // 控件接管了该次触摸 (拖动进度条 / 音量条): 已生效的加速需要恢复, 跳转与提示均不执行.
        if (ended === "speed" && video != null) {
          video.playbackRate = rateBeforeHold;
        }
        onSpeedHold(false);
        onSeekPreview(null);
        return;
      }
      if (ended === "level") {
        // 亮度与音量都是实时生效的, 松开不再做事.
        return;
      }
      if (video == null) {
        onSpeedHold(false);
        onSeekPreview(null);
        return;
      }
      if (ended === "speed") {
        video.playbackRate = rateBeforeHold;
        onSpeedHold(false);
        return;
      }
      if (ended === "seek") {
        const duration = Number.isFinite(video.duration)
          ? video.duration
          : Number.POSITIVE_INFINITY;
        video.currentTime = Math.min(Math.max(baseSeconds + deltaSeconds, 0), duration);
        onSeekPreview(null);
        return;
      }
      // 这次触摸只用于展开菜单: 不参与双击判定. 松手后的 click 由菜单按这个时刻吞掉, 见 ContextMenu.
      if (ended === "menu") {
        lastTapAt = 0;
        onMenuTouchEnd();
        return;
      }
      // 两次落在双击窗口内就切换播放状态; 单击仍由 media-chrome 切换控件显隐.
      const now = event.timeStamp;
      if (now - lastTapAt < DOUBLE_CLICK_MS) {
        lastTapAt = 0;
        togglePlayback(video);
        return;
      }
      lastTapAt = now;
    };

    const handleContextMenu = (event: MouseEvent) => {
      if (lastPointerType !== "touch") {
        return;
      }
      // 在捕获阶段拦截: 事件因此不会到达画面, 视频右键菜单的监听不会展开.
      event.preventDefault();
      event.stopPropagation();
    };

    controller.addEventListener("pointerdown", handlePointerDown, true);
    controller.addEventListener("pointermove", handlePointerMove, true);
    controller.addEventListener("pointerup", handlePointerEnd, true);
    controller.addEventListener("pointercancel", handlePointerEnd, true);
    controller.addEventListener("contextmenu", handleContextMenu, true);
    return () => {
      clearLongPress();
      controller.removeAttribute(GESTURE_ATTRIBUTE);
      controller.removeEventListener("pointerdown", handlePointerDown, true);
      controller.removeEventListener("pointermove", handlePointerMove, true);
      controller.removeEventListener("pointerup", handlePointerEnd, true);
      controller.removeEventListener("pointercancel", handlePointerEnd, true);
      controller.removeEventListener("contextmenu", handleContextMenu, true);
    };
  }, [
    controllerRef,
    onLevelChange,
    onMenuTouchEnd,
    onOpenMenu,
    onSeekPreview,
    onSpeedHold,
    readLevel,
    seekable,
    videoRef,
  ]);
}

/**
 * 画面的单击与双击.
 *
 * media-chrome 的手势层对每次 click 立即切换播放/暂停, 双击因此会先暂停再恢复, 画面停顿一次. 鼠标与触控笔
 * 的点击由本层接管: 第一次单击等待超过 `DOUBLE_CLICK_MS` 再执行, 窗口内出现第二次点击则切换全屏. 触摸的
 * 点击不接管, 仍由手势层即时切换 — 以双击切换全屏会与触摸平台的连击手势冲突.
 *
 * 判定与手势层保持一致, 否则两处判定会出现分歧: 目标须为视频或控制器自身 (画面上的控件各自处理点击;
 * 拖动进度条后在画面上松开时, 浏览器把 click 的目标定为两者的最近公共祖先, 即控制器), 拖动期间
 * (`gesturesdisabled`) 不计数.
 *
 * 接管后这些点击在控制器处停止传播: 手势层挂在控制器上的监听与更外层的冒泡阶段监听均收不到. 控制条按钮、
 * 菜单与浮层的点击目标不是画面, 不进入这条路径.
 *
 * 返回的函数用于取消已排队的那次单击 (右键菜单收起时调用).
 */
function useClickGestures(
  controllerRef: RefObject<MediaControllerElement | null>,
  videoRef: RefObject<HTMLVideoElement | null>,
  fullscreenButtonRef: RefObject<MediaFullscreenButtonElement | null>,
) {
  // 已排队但尚未执行的那次单击; 菜单展开时取消它, 该次点击只用于收起菜单.
  const cancelPendingClickRef = useRef<() => void>(() => undefined);

  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    // 指针类型取自 pointerdown: click 事件在部分浏览器里不带该信息; 缺省值与手势层一致, 均按鼠标处理.
    let pointerType = "mouse";
    let pendingClick: number | null = null;
    // 按下瞬间控制条是否仅处于淡出状态. 触摸会立即让控制条开始淡入, 因此该次触摸的后续动作必须在此处确定:
    // 否则同一次触摸的 click 会落在已经恢复显示的进度条与按钮上 — 隐藏状态下的一次点按会跳转进度或展开菜单.
    let revealOnly = false;

    const handlePointerDown = (event: PointerEvent) => {
      pointerType = event.pointerType;
      revealOnly =
        controller.hasAttribute(USER_INACTIVE_ATTRIBUTE) &&
        !controller.hasAttribute(MEDIA_PAUSED_ATTRIBUTE);
      // 标志必须在事件派发到控件之前设置: 触摸的定位动作从 `touchstart` 开始, 只拦截 pointerdown 无法阻止它.
      controller.toggleAttribute(REVEAL_ATTRIBUTE, revealOnly);
    };

    const handleClick = (event: MouseEvent) => {
      const reveal = revealOnly;
      revealOnly = false;
      controller.removeAttribute(REVEAL_ATTRIBUTE);
      if (reveal) {
        // 只呼出控制条: 该次点击不落到任何控件, 也不判断为画面的单击.
        event.stopPropagation();
        return;
      }
      const video = videoRef.current;
      const target = event.composedPath()[0];
      if (video == null || (target !== video && target !== controller)) {
        return;
      }
      if (pointerType === "touch" || controller.hasAttribute(GESTURES_DISABLED_ATTRIBUTE)) {
        return;
      }
      // 手势层的 click 监听挂在控制器上; 在捕获阶段拦截, 该次点击才不会被它同时判断为单击.
      event.stopPropagation();
      if (pendingClick != null) {
        window.clearTimeout(pendingClick);
        pendingClick = null;
        // 进入还是退出全屏由全屏按钮判定, 它按自身的全屏状态发出请求.
        fullscreenButtonRef.current?.handleClick(event);
        return;
      }
      pendingClick = window.setTimeout(() => {
        pendingClick = null;
        togglePlayback(videoRef.current);
      }, DOUBLE_CLICK_MS);
    };

    cancelPendingClickRef.current = () => {
      if (pendingClick != null) {
        window.clearTimeout(pendingClick);
        pendingClick = null;
      }
    };

    const clearReveal = () => {
      controller.removeAttribute(REVEAL_ATTRIBUTE);
    };

    controller.addEventListener("pointerdown", handlePointerDown, true);
    controller.addEventListener("click", handleClick, true);
    controller.addEventListener("pointercancel", clearReveal, true);
    return () => {
      cancelPendingClickRef.current = () => undefined;
      controller.removeEventListener("pointerdown", handlePointerDown, true);
      controller.removeEventListener("click", handleClick, true);
      controller.removeEventListener("pointercancel", clearReveal, true);
      clearReveal();
      if (pendingClick != null) {
        window.clearTimeout(pendingClick);
      }
    };
  }, [controllerRef, fullscreenButtonRef, videoRef]);

  return cancelPendingClickRef;
}

/**
 * 拖动进度条或音量条期间关闭媒体手势层.
 *
 * 指针若在画面上松开, 浏览器会把随后的 click 目标定为控制器 — 按下与松开的最近公共祖先; 手势层按「目标在
 * 允许列表内且坐标位于播放器内」判定, 于是把该次拖动判断为点击, 切换播放/暂停. 拖动期间设置
 * `gesturesdisabled`, 手势层被隐藏且自身盒子为 0, 命中判定不成立.
 *
 * 撤销必须晚于该次 click: 在捕获阶段撤销时手势层恢复为有盒子, 判定同样成立. 先注册一次性的捕获监听等待
 * 该次 click 结束, 再在下一个任务中恢复; 指针在窗口外松开时不会产生 click, 由兜底定时器收尾.
 */
const DRAG_GUARD_MAX_MS = 400;

function useDragGestureGuard(
  controllerRef: RefObject<MediaControllerElement | null>,
  onDragEnd: () => void,
) {
  const draggingRef = useRef(false);
  const restoreTimerRef = useRef<number | null>(null);
  const clickListenerRef = useRef<(() => void) | null>(null);

  const restore = useCallback(() => {
    if (clickListenerRef.current != null) {
      document.removeEventListener("click", clickListenerRef.current, true);
      clickListenerRef.current = null;
    }
    if (restoreTimerRef.current != null) {
      window.clearTimeout(restoreTimerRef.current);
      restoreTimerRef.current = null;
    }
    controllerRef.current?.removeAttribute(GESTURES_DISABLED_ATTRIBUTE);
  }, [controllerRef]);

  const finishDrag = useCallback(() => {
    if (!draggingRef.current) {
      return;
    }
    draggingRef.current = false;
    onDragEnd();
    const onNextTask = () => {
      window.setTimeout(restore, 0);
    };
    clickListenerRef.current = onNextTask;
    document.addEventListener("click", onNextTask, true);
    restoreTimerRef.current = window.setTimeout(restore, DRAG_GUARD_MAX_MS);
  }, [onDragEnd, restore]);

  useEffect(() => {
    document.addEventListener("pointerup", finishDrag, true);
    document.addEventListener("pointercancel", finishDrag, true);
    return () => {
      document.removeEventListener("pointerup", finishDrag, true);
      document.removeEventListener("pointercancel", finishDrag, true);
      restore();
    };
  }, [finishDrag, restore]);

  const onDragStart = useCallback(() => {
    draggingRef.current = true;
    controllerRef.current?.setAttribute(GESTURES_DISABLED_ATTRIBUTE, "");
  }, [controllerRef]);

  return { onDragStart };
}

export type PlaybackPlayerProps = {
  href: string;
  kind: "video" | "hls";
  seekable: boolean;
  /** 字幕轨; 略过时表示没有字幕. */
  tracks?: PlaybackSubtitleItem[];
  /** 跳转请求与回执; 没有跳转入口的场合略过. */
  seek?: PlaybackSeek;
  /** 挂载后立即开始播放, 用于由点击挂载播放器的场合. */
  autoPlay?: boolean;
  /** 把播放位置发成一条评论; 没有评论入口的场合 (预告片) 略过, 右键菜单相应少一项. */
  onComment?: (seconds: number) => void;
  onFailed: (failure: HlsFailure | null) => void;
};

/**
 * 跳转请求.
 * `nonce` 必须由调用方严格递增: 播放器依据它与已处理的请求判重, 复用同一个值会被判断为已处理而忽略;
 * 请求被清空后重新从 1 计数即会命中该情况.
 */
export type SeekRequest = {
  seconds: number;
  nonce: number;
};

/** 跳转请求与它的回执. 两者必须成对给出: 播放器按请求定位后调用 `onHandled`, 由调用方清除请求. */
export type PlaybackSeek = {
  request: SeekRequest;
  onHandled: () => void;
};

export function PlaybackPlayer({
  href,
  kind,
  seekable,
  tracks = [],
  seek,
  autoPlay = false,
  onComment,
  onFailed,
}: PlaybackPlayerProps) {
  const { t } = useTranslation("metadata");
  const videoRef = useRef<HTMLVideoElement>(null);
  const onFailedRef = useLatestRef(onFailed);
  const useNativeSrc = kind === "video" || nativeHlsSupported();
  const controllerRef = useRef<MediaControllerElement>(null);
  const fullscreenButtonRef = useRef<MediaFullscreenButtonElement>(null);
  const rateButtonRef = useRef<MediaPlaybackRateMenuButtonElement>(null);
  const rateMenuRef = useRef<MediaChromeMenuElement>(null);
  const rateCloseTimerRef = useRef<number | null>(null);
  // 菜单里的勾选态只在展开时需要, 因此在展开时读取一次, 不订阅 ratechange.
  const [playbackRate, setPlaybackRate] = useState(1);

  /**
   * 粗指针 (触屏) 上倍速改为右侧滑出面板: 悬浮菜单依靠指针进入展开, 触屏既没有悬停也没有离开 —
   * 全屏播放为横屏, 视口很宽, 依据宽度判断会退回鼠标形态, 因此按指针类型判定.
   *
   * 首帧必须取到真值, 不允许交由 effect 补充: 预告片挂载后立即开始播放, 该次播放的监听必须在此次挂载内
   * 即具备粗指针.
   */
  const coarsePointer = useMediaQuery("(pointer: coarse)", undefined, {
    getInitialValueInEffect: false,
  });
  const [rateSheetOpen, setRateSheetOpen] = useState(false);
  const rateSheetVisible = coarsePointer && rateSheetOpen;

  // 面板展开期间固定控制条与进度条: 展开本身重置了 media-chrome 的空闲计时, 随后它们再次淡出, 表现为进度条闪烁.
  // `noautohide` 必须加在被淡出的元素本身 — 控制器上的同名属性只作用于控制器自身的行为, 不加在子元素上它们照旧淡出.
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    const pinned = controller.querySelectorAll(
      `media-control-bar, media-time-range, .${classes.scrim}, .${classes.centerPlayLayer}`,
    );
    for (const element of pinned) {
      element.toggleAttribute("noautohide", rateSheetVisible);
    }
  }, [controllerRef, rateSheetVisible]);

  // 右键菜单: 只记录点按位置. 复制的秒数在点按条目时读取, 因此不订阅 timeupdate (订阅会使整个播放器
  // 每秒重新渲染).
  const [contextMenu, setContextMenu] = useState<ContextMenuAnchor | null>(null);

  // 画面的单击、双击与它们的排队状态: 菜单开合都要能取消排队中的那次单击.
  const cancelPendingClickRef = useClickGestures(controllerRef, videoRef, fullscreenButtonRef);

  // 触屏暂停时长按已展开菜单: 记录触摸松手的时刻, 供菜单判断紧随其后的 click 属于这次长按 (见 ContextMenu).
  const longPressReleaseAtRef = useRef<number | null>(null);

  // 触屏手势的提示: 长按加速与横滑拖进度, 与音量提示同形 (渲染位置见下方提示层).
  const [speedHold, setSpeedHold] = useState(false);
  const [seekPreview, setSeekPreview] = useState<SeekPreview | null>(null);

  const openContextMenu = useCallback(
    (anchor: ContextMenuAnchor) => {
      // 右键之前若已有一次左键单击在排队 (先左键后右键的连击), 它不应在菜单展开后切换播放状态.
      cancelPendingClickRef.current();
      setContextMenu(anchor);
    },
    [cancelPendingClickRef],
  );
  useVideoContextMenu(controllerRef, videoRef, openContextMenu);

  const readSeconds = useCallback(() => videoRef.current?.currentTime ?? 0, [videoRef]);

  // 触摸松开时记录时刻: 菜单据此吞掉紧随其后的那次 click (它属于展开菜单的长按).
  const markMenuTouchEnd = useCallback(() => {
    longPressReleaseAtRef.current = performance.now();
  }, []);

  // 触屏暂停时长按的菜单入口: 位置与鼠标右键一致, 同样按点按处展开.
  const openContextMenuAt = useCallback(
    (clientX: number, clientY: number) => {
      const controller = controllerRef.current;
      if (controller == null) {
        return;
      }
      openContextMenu(
        contextMenuAnchor(controller, new MouseEvent("contextmenu", { clientX, clientY })),
      );
    },
    [controllerRef, openContextMenu],
  );

  // 收起菜单的那一次点击只用于收起: 取消它排队中的单击, 否则画面会同时切换播放/暂停.
  // 交还焦点只发生在点按菜单条目之后 (此时焦点位于菜单项上), 点击其它位置收起时不收回焦点.
  const closeContextMenu = useCallback(
    (restoreFocus: boolean) => {
      cancelPendingClickRef.current();
      setContextMenu(null);
      if (restoreFocus) {
        focusPlayer(controllerRef);
      }
    },
    [cancelPendingClickRef, controllerRef],
  );

  const cancelRateClose = useCallback(() => {
    if (rateCloseTimerRef.current != null) {
      window.clearTimeout(rateCloseTimerRef.current);
      rateCloseTimerRef.current = null;
    }
  }, []);

  const closeRateMenu = useCallback(() => {
    const menu = rateMenuRef.current;
    if (menu != null && !menu.hidden) {
      rateButtonRef.current?.handleClick();
      // 菜单展开时会将焦点移至自身, 收起后交还播放器; 否则方向键等快捷键不再生效.
      focusPlayer(controllerRef);
    }
  }, []);

  // media-chrome 的菜单只响应点击, 这里在指针进入按钮时展开; 触屏没有悬停, 该次进入忽略.
  const openRateMenu = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      if (event.pointerType !== "mouse") {
        return;
      }
      cancelRateClose();
      // 鼠标形态下不渲染滑出菜单, 一并清除它可能留下的展开态.
      setRateSheetOpen(false);
      const video = videoRef.current;
      if (video != null) {
        setPlaybackRate(video.playbackRate);
      }
      const menu = rateMenuRef.current;
      if (menu != null && menu.hidden) {
        rateButtonRef.current?.handleClick();
      }
    },
    [cancelRateClose, videoRef],
  );

  const openRateSheet = useCallback(() => {
    const video = videoRef.current;
    if (video != null) {
      setPlaybackRate(video.playbackRate);
    }
    setRateSheetOpen(true);
  }, [videoRef]);

  const closeRateSheet = useCallback(() => setRateSheetOpen(false), []);

  // 粗指针下倍速按钮的点击改为展开滑出菜单: 在捕获阶段截获, media-chrome 的菜单不会展开.
  const interceptRateButtonClick = useCallback(
    (event: ReactMouseEvent<HTMLDivElement>) => {
      if (!coarsePointer) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      openRateSheet();
    },
    [coarsePointer, openRateSheet],
  );

  const scheduleRateClose = useCallback(() => {
    cancelRateClose();
    rateCloseTimerRef.current = window.setTimeout(() => {
      rateCloseTimerRef.current = null;
      closeRateMenu();
    }, HOVER_CLOSE_DELAY_MS);
  }, [cancelRateClose, closeRateMenu]);

  useEffect(() => cancelRateClose, [cancelRateClose]);

  // 评论时间戳的跳转: 定位后立即播放, 与主流播放器点击时间戳的行为一致.
  // 同一秒数可能被连续点按, 因此依据 nonce 判重, 不依据内容判重.
  //
  // 元素尚未取得媒体资源 (readyState 为 HAVE_NOTHING) 时写 currentTime 只记录默认播放起点, 不产生
  // seeking 事件; hls.js 的起点只来自 seeking 事件与自身配置, 于是它从片头开始加载, 该次跳转不生效.
  // 目标因此先记录, 待元素能够定位 (loadedmetadata / canplay) 时再写入.
  const handledSeekRef = useRef(0);
  const pendingSeekRef = useRef<number | null>(null);

  const applyPendingSeek = useCallback(() => {
    const video = videoRef.current;
    const seconds = pendingSeekRef.current;
    if (video == null || seconds == null || video.readyState === HTMLMediaElement.HAVE_NOTHING) {
      return;
    }
    pendingSeekRef.current = null;
    video.currentTime = Math.max(seconds, 0);
    // 自动播放可能被浏览器拒绝; 那时位置已经跳过去了, 不额外提示.
    void video.play().catch(() => undefined);
  }, [videoRef]);

  useEffect(() => {
    const video = videoRef.current;
    if (video == null) {
      return;
    }
    video.addEventListener("loadedmetadata", applyPendingSeek);
    video.addEventListener("canplay", applyPendingSeek);
    return () => {
      video.removeEventListener("loadedmetadata", applyPendingSeek);
      video.removeEventListener("canplay", applyPendingSeek);
    };
  }, [applyPendingSeek, videoRef]);

  // 请求与回执取自同一项: 类型上不存在只给出其中之一的跳转. 依赖取该项里的两个值, 调用方每次渲染重建整项
  // 也不会让下面的副作用重新执行.
  const seekRequest = seek?.request ?? null;
  const onSeekHandled = seek?.onHandled;

  useEffect(() => {
    if (seekRequest == null || seekRequest.nonce === handledSeekRef.current) {
      return;
    }
    handledSeekRef.current = seekRequest.nonce;
    pendingSeekRef.current = seekRequest.seconds;
    applyPendingSeek();
    onSeekHandled?.();
  }, [applyPendingSeek, onSeekHandled, seekRequest]);

  // 调整提示 (音量 / 亮度) 由 React 状态控制显隐, 不随控件自动隐藏, 见渲染处的提示层.
  const [hud, setHud] = useState<{ kind: HudKind; level: number } | null>(null);
  const hudTimerRef = useRef<number | null>(null);

  const showHud = useCallback((subject: HudKind, level: number) => {
    setHud({ kind: subject, level });
    if (hudTimerRef.current != null) {
      window.clearTimeout(hudTimerRef.current);
    }
    hudTimerRef.current = window.setTimeout(() => {
      hudTimerRef.current = null;
      setHud(null);
    }, VOLUME_INDICATOR_MS);
  }, []);

  useEffect(
    () => () => {
      if (hudTimerRef.current != null) {
        window.clearTimeout(hudTimerRef.current);
      }
    },
    [],
  );

  /**
   * 壳提供的系统音量与亮度; 不在壳内时为 null, 音量与亮度退回元素音量与画面叠加层.
   *
   * 只取一次: 桥的可用性在播放器存活期间不变, 而音量与亮度的手势回调必须是稳定引用.
   */
  const [systemLevels] = useState(shellSystemLevels);

  // 音量状态即用户看到的音量: 浏览器内是媒体元素音量 (静音即 0), 壳内是系统媒体音量.
  // 浏览器内值随存储初始化, 装载时滑杆与图标直接落在上次的音量上; 写入存储只由用户操作触发.
  // 壳内从系统读当前值, 存储的偏好留给浏览器路径.
  const [volume, setVolume] = useState(() =>
    systemLevels == null ? readStoredVolume() : systemLevels.volume(),
  );
  // 壳内本应用的静音状态: 静音只压住本应用, 系统媒体音量不变 (把系统音量置 0 会连带静音其它应用).
  // 浏览器内静音就是音量 0, 没有这一层.
  const [muted, setMuted] = useState(false);
  // 亮度是画面叠加层的透明度 (网页无法读取系统亮度): 0.2 ~ 1 相对原片, 只在本次会话内有效.
  // 壳内亮度写在窗口上, 这里保持 1 —— 叠加层再压暗一次会使手势的作用位置与画面不一致.
  const [brightness, setBrightness] = useState(1);
  // 手势的基值来自这几个 ref: 手势回调必须是稳定引用, 不能跟着 state 变.
  const volumeRef = useRef(volume);
  const brightnessRef = useRef(brightness);
  const mutedRef = useRef(muted);

  useEffect(() => {
    volumeRef.current = volume;
    brightnessRef.current = brightness;
    mutedRef.current = muted;
  }, [brightness, muted, volume]);
  // 取消静音要回到的音量. 存储里只有当前音量, 0 之后无从取回, 因此这份记忆只保留在本次会话内.
  const lastNonZeroVolumeRef = useRef(volume === 0 ? 1 : volume);
  // 最近一次真正写入系统的音量与亮度: 系统值按档位 / 灰度生效, 同档重复写入只是多一次跨进程调用.
  const landedVolumeRef = useRef<number | null>(null);
  const landedBrightnessRef = useRef<number | null>(null);

  const applyVolume = useCallback(
    (next: number) => {
      const video = videoRef.current;
      if (video != null) {
        video.volume = next;
      }
      if (next > 0) {
        lastNonZeroVolumeRef.current = next;
      }
      setVolume(next);
    },
    [videoRef],
  );

  // 音量变化只由用户操作发起 (滑杆、方向键、手势、静音按钮), 因此提示与存储都在操作处处理, 不订阅
  // volumechange: 订阅会把装载时的恢复也判断为一次调整.
  //
  // 壳内的写入目标是系统媒体音量, 元素音量只在静音时为 0 — 两者相乘会使手势拖到满格只得到系统音量的
  // 一部分. 元素音量为 0 即手机媒体静音, 与浏览器内「静音即音量 0」同形; 静音按钮不经由此路径, 它只作用
  // 于本应用.
  //
  // 写入前先取整到系统档位并排除同档的重复请求: 音量按档位生效, 一档之内写入多少次都是同一个结果, 而
  // 每次写入都要跨进程进入 AudioService 并触发系统音量变更广播; 一次手势会写入上百次, 音频流在静音那一
  // 步被反复切换, 画面随之卡顿.
  const setVolumeFromUser = useCallback(
    (next: number) => {
      if (systemLevels != null) {
        const step = systemLevels.volumeStep;
        const level = step > 0 ? Math.min(Math.round(next / step) * step, 1) : next;
        const landed = landedVolumeRef.current;
        if (landed != null && Math.abs(level - landed) < (step > 0 ? step : 0.001) / 2) {
          return;
        }
        landedVolumeRef.current = level;
        systemLevels.setVolume(level);
        // 元素音量不随音量操作改变: 声音由系统音量决定, 而在拖动途中修改元素音量会使 WebView 的音频轨在静音点
        // 停止、恢复时重新连接, 画面随之卡顿. 只有本应用处于静音 (元素为 0, 由静音按钮设置) 时, 音量回升才需要
        // 还原元素音量.
        const video = videoRef.current;
        if (video != null && level > 0 && video.volume === 0) {
          video.volume = 1;
        }
        setMuted(level === 0);
        setVolume(level);
        showHud("volume", level);
        return;
      }
      applyVolume(next);
      showHud("volume", next);
      writeStoredVolume(next);
    },
    [applyVolume, showHud, systemLevels, videoRef],
  );

  // 恢复存储的音量. 滑杆与提示的取值来自 React 状态, 这里只写媒体元素; 存在存储里的音量为 0 时即为静音.
  // 壳内音量由系统值决定, 元素音量固定满格.
  useEffect(() => {
    const video = videoRef.current;
    if (video != null) {
      video.volume = systemLevels == null ? readStoredVolume() : 1;
    }
  }, [systemLevels]);

  // 壳内亮度写在窗口上, 离开播放器时交还系统值; 叠加层没有这份状态, 因此只在壳内需要.
  // 整页卸载 (刷新 / 跳走) 不走 React 的清理, 因此另接 `pagehide` —— 否则窗口会一直停在播放期间的亮度.
  useEffect(() => {
    if (systemLevels == null) {
      return;
    }
    const clear = () => systemLevels.clearBrightness();
    window.addEventListener("pagehide", clear);
    return () => {
      window.removeEventListener("pagehide", clear);
      clear();
    };
  }, [systemLevels]);

  // 手势与逐级调整的基值读取都经由稳定引用: 它们变化会重建手势监听, 正在进行的手势会中断.
  // 壳内基值取系统当前值 — 手势相对的是用户此刻看到的音量与亮度, 不是页面记住的值; 本应用静音时音量读作 0.
  const readLevel = useCallback(
    (level: HudKind) => {
      if (systemLevels != null) {
        if (level !== "volume") {
          return systemLevels.brightness();
        }
        return mutedRef.current ? 0 : systemLevels.volume();
      }
      return level === "volume" ? volumeRef.current : brightnessRef.current;
    },
    [systemLevels],
  );

  // 从 0 起调与从任何音量起调同形: 逐级加减一档, 不做「恢复上次音量」的特例.
  // 基值取当前音量, 因此系统音量键或系统界面改过之后, 这里从新值接着走; 已经在端点时不写 ——
  // 壳内写 0 会静音手机上的其它播放, 一次「音量减」不该有此副作用.
  const stepVolume = useCallback(
    (delta: number) => {
      const base = readLevel("volume");
      const next = Math.min(Math.max(Math.round((base + delta) * 100) / 100, 0), 1);
      if (next === base) {
        return;
      }
      setVolumeFromUser(next);
    },
    [readLevel, setVolumeFromUser],
  );

  // 静音按钮与 `m` 快捷键都请求静音位; 浏览器内本播放器把静音实现为音量 0, 因此在控制器上就地截获这两条请求,
  // 换成音量请求再重新派发. 必须使用 stopImmediatePropagation: 控制器自身的监听挂在同一元素上.
  //
  // 壳内静音只作用于本应用: 把系统媒体音量置 0 会连带静音其它应用, 因此这里修改元素音量并记录静音状态;
  // 音量轴仍以系统值为准, 所以解除静音要回到系统当前值.
  const toggleMute = useCallback(() => {
    if (systemLevels != null) {
      const video = videoRef.current;
      if (video == null) {
        return;
      }
      const level = muted ? systemLevels.volume() : 0;
      video.volume = muted ? 1 : 0;
      // 静音不改变系统音量, 但它改变了页面呈现的音量: 记录下来, 否则下一次拖动会被判断为同档而丢弃第一次调整.
      landedVolumeRef.current = level;
      setMuted(!muted);
      setVolume(level);
      showHud("volume", level);
      return;
    }
    setVolumeFromUser(volume === 0 ? lastNonZeroVolumeRef.current : 0);
  }, [muted, setVolumeFromUser, showHud, systemLevels, videoRef, volume]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    const handle = (event: Event) => {
      event.stopImmediatePropagation();
      toggleMute();
    };
    controller.addEventListener("mediamuterequest", handle, true);
    controller.addEventListener("mediaunmuterequest", handle, true);
    return () => {
      controller.removeEventListener("mediamuterequest", handle, true);
      controller.removeEventListener("mediaunmuterequest", handle, true);
    };
  }, [toggleMute]);

  const { onKeyDown, onKeyUp } = usePlayerKeys(
    controllerRef,
    videoRef,
    seekable,
    stepVolume,
    setSpeedHold,
  );

  const handleLevelChange = useCallback(
    (level: HudKind, value: number) => {
      if (level === "volume") {
        // 与滑杆同一条路径: 提示与存储都在里面处理.
        setVolumeFromUser(value);
        return;
      }
      if (systemLevels != null) {
        // 壳内亮度写入窗口亮度, 由屏幕决定下限; 叠加层保持全透明. 窗口亮度只有 8 位有效, 同一灰度不重复写入 —
        // 一次手势会写入上百次, 亮度未变化时那些调用都是多余的跨进程写入.
        const landed = landedBrightnessRef.current;
        if (landed != null && Math.round(landed * 255) === Math.round(value * 255)) {
          return;
        }
        landedBrightnessRef.current = value;
        systemLevels.setBrightness(value);
        showHud("brightness", value);
        return;
      }
      // 亮度保留 20% 的下限: 全黑无法恢复, 且没有实际意义.
      const next = Math.max(value, MIN_BRIGHTNESS);
      setBrightness(next);
      showHud("brightness", next);
    },
    [setVolumeFromUser, showHud, systemLevels],
  );

  useTouchGestures(
    controllerRef,
    videoRef,
    seekable,
    setSpeedHold,
    setSeekPreview,
    handleLevelChange,
    readLevel,
    openContextMenuAt,
    markMenuTouchEnd,
  );

  // 指针点按不留下焦点环: 壳内的 WebView 会给聚焦的元素绘制一圈方框; 键盘交互时移除该标志, 反馈照旧.
  useEffect(() => {
    const controller = controllerRef.current;
    if (controller == null) {
      return;
    }
    const markPointer = () => controller.setAttribute(POINTER_FOCUS_ATTRIBUTE, "");
    const markKeyboard = () => controller.removeAttribute(POINTER_FOCUS_ATTRIBUTE);
    controller.addEventListener("pointerdown", markPointer, true);
    controller.addEventListener("keydown", markKeyboard, true);
    return () => {
      controller.removeEventListener("pointerdown", markPointer, true);
      controller.removeEventListener("keydown", markKeyboard, true);
    };
  }, [controllerRef]);

  useFullscreenScrollRestore(controllerRef);
  useFullscreenLandscape(controllerRef);
  // 起播的监听必须先于起播本身注册: 预告片挂载后立即起播, 该次起播同样要进入全屏.
  useFullscreenOnPlay(videoRef, fullscreenButtonRef, coarsePointer);
  useExitFullscreenOnEnded(videoRef, fullscreenButtonRef, coarsePointer);
  useAutoPlay(videoRef, autoPlay);

  const applyPlaybackRate = useCallback(
    (rate: number) => {
      const video = videoRef.current;
      if (video != null) {
        video.playbackRate = rate;
      }
      setPlaybackRate(rate);
    },
    [videoRef],
  );

  // 音量条的焦点位于 shadow DOM 内, `:focus-within` 在 WebKit 下不匹配宿主, 因此自行跟踪指针与焦点.
  const [volumePanelOpen, setVolumePanelOpen] = useState(false);
  // 拖动期间即使指针移出浮层也保持展开, 否则滑杆会拖到一半消失.
  const [volumeDragging, setVolumeDragging] = useState(false);

  const endVolumeDrag = useCallback(() => setVolumeDragging(false), []);
  const dragGuard = useDragGestureGuard(controllerRef, endVolumeDrag);
  const handleDragStart = dragGuard.onDragStart;

  const startVolumeDrag = useCallback(() => {
    setVolumeDragging(true);
    handleDragStart();
  }, [handleDragStart]);

  const openVolumePanel = useCallback(() => setVolumePanelOpen(true), []);

  // 只处理键盘焦点: 程序化交还的焦点 (例如倍速菜单收起时把焦点还给音量条) 不应展开浮层.
  const handleVolumeFocus = useCallback(
    (event: FocusEvent<HTMLDivElement>) => {
      const target = event.target;
      if (target instanceof HTMLElement && !target.matches(":focus-visible")) {
        return;
      }
      openVolumePanel();
    },
    [openVolumePanel],
  );

  const handleVolumeBlur = useCallback((event: FocusEvent<HTMLDivElement>) => {
    const next = event.relatedTarget;
    if (next instanceof Node && event.currentTarget.contains(next)) {
      return;
    }
    setVolumePanelOpen(false);
  }, []);

  useEffect(() => {
    if (useNativeSrc) {
      return;
    }
    const video = videoRef.current;
    if (video == null) {
      return;
    }
    let cancelled = false;
    let destroy: (() => void) | undefined;
    void import("hls.js").then((module) => {
      if (cancelled || videoRef.current == null) {
        return;
      }
      const Hls = module.default;
      if (!Hls.isSupported()) {
        onFailedRef.current(null);
        return;
      }
      const hls = new Hls({
        xhrSetup(xhr) {
          xhr.withCredentials = true;
        },
      });
      if (cancelled) {
        hls.destroy();
        return;
      }
      hls.loadSource(href);
      hls.attachMedia(video);
      hls.on(Hls.Events.ERROR, (_event, data) => {
        if (data.fatal) {
          onFailedRef.current(hlsFailure(data, href));
        }
      });
      destroy = () => {
        hls.destroy();
      };
    });
    return () => {
      cancelled = true;
      destroy?.();
    };
  }, [href, useNativeSrc, onFailedRef]);

  return (
    <>
      <MediaController
        ref={controllerRef}
        className={classes.controller}
        hotkeys={ARROW_HOTKEYS_OFF}
        // 音量与静音偏好只留本播放器自己的一份, 见 VOLUME_PREF_KEY.
        noVolumePref
        noMutedPref
        onKeyDown={onKeyDown}
        onKeyUp={onKeyUp}
      >
        <video
          slot="media"
          ref={videoRef}
          src={useNativeSrc ? href : undefined}
          playsInline
          preload="metadata"
          // 原生播放路径没有 hls.js 错误数据, 失败原因由探测结果说明.
          onError={() => onFailedRef.current(null)}
        >
          <SubtitleTracks tracks={tracks} />
        </video>
        <MediaLoadingIndicator slot="centered-chrome" />
        {/* 亮度是叠加层, 由竖直滑动写入. */}
        <div className={classes.dim} style={{ opacity: 1 - brightness }} aria-hidden="true" />
        <div className={classes.scrim} aria-hidden="true" />
        {/* 触屏上的居中大按钮: 与控制条同进同出 (media-chrome 把控制器内的非媒体子节点一起淡出). */}
        {coarsePointer ? (
          <div className={classes.centerPlayLayer}>
            <button
              type="button"
              className={classes.centerPlay}
              tabIndex={-1}
              aria-label={t("detail.playbackToggle")}
              onClick={() => togglePlayback(videoRef.current)}
            >
              <span className={classes.centerPlayIcon}>
                <IconPlayerPlayFilled size={40} />
              </span>
              <span className={classes.centerPauseIcon}>
                <IconPlayerPauseFilled size={40} />
              </span>
            </button>
          </div>
        ) : null}
        <MediaControlBar>
          <MediaPlayButton />
          <MediaTimeDisplay showDuration />
          <div className={classes.barSpacer} aria-hidden="true" />
          {/* 音量收在按钮上方的浮层里, 指针进入或其中获得焦点时展开. */}
          <div
            className={classes.popupHost}
            data-open={volumePanelOpen || volumeDragging ? "true" : undefined}
            onPointerEnter={openVolumePanel}
            onPointerLeave={() => setVolumePanelOpen(false)}
            onFocus={handleVolumeFocus}
            onBlur={handleVolumeBlur}
          >
            <MediaMuteButton />
            {/* 触屏上不提供拖动的滑杆: 音量使用竖直滑动 (见 useTouchGestures), 按钮只处理静音.
                判据是指针类型: 鼠标在窄窗口里既没有滑杆也没有触屏手势, 依据宽度判定会使两者都不成立. */}
            {coarsePointer ? null : (
              <div className={classes.volumePanel} onPointerDown={startVolumeDrag}>
                <Slider
                  orientation="vertical"
                  size="sm"
                  w={16}
                  h={96}
                  thumbSize={14}
                  min={0}
                  max={1}
                  step={0.05}
                  value={volume}
                  onChange={setVolumeFromUser}
                  label={(value) => `${Math.round(value * 100)}%`}
                  aria-label={t("detail.playbackVolume")}
                  color="brand"
                  styles={{ track: { backgroundColor: "rgb(255 255 255 / 0.32)" } }}
                />
              </div>
            )}
          </div>
          <div
            className={classes.popupHost}
            onClickCapture={interceptRateButtonClick}
            onPointerEnter={openRateMenu}
            onPointerLeave={scheduleRateClose}
          >
            <MediaPlaybackRateMenuButton ref={rateButtonRef} invokeTarget={RATE_MENU_ID} />
            {coarsePointer ? null : (
              <MediaChromeMenu id={RATE_MENU_ID} ref={rateMenuRef} hidden>
                {PLAYBACK_RATES.map((rate) => (
                  <MediaChromeMenuItem
                    key={rate}
                    value={String(rate)}
                    type="radio"
                    checked={rate === playbackRate}
                    onClick={() => applyPlaybackRate(rate)}
                  >
                    {`${rate}x`}
                  </MediaChromeMenuItem>
                ))}
              </MediaChromeMenu>
            )}
          </div>
          {tracks.length > 0 ? <MediaCaptionsMenuButton /> : null}
          <MediaFullscreenButton ref={fullscreenButtonRef} />
          {tracks.length > 0 ? <MediaCaptionsMenu hidden /> : null}
        </MediaControlBar>
        {seekable ? <MediaTimeRange onPointerDown={handleDragStart} /> : null}
        {/* 触屏倍速: 右侧滑出面板. 放在控制器内, 因此全屏下同样可见 (全屏只渲染控制器子树). */}
        {rateSheetVisible ? (
          <>
            <button
              type="button"
              className={classes.sheetBackdrop}
              onClick={closeRateSheet}
              aria-label={t("detail.playbackClose")}
            />
            <div className={classes.rateSheet} role="menu" aria-label={t("detail.playbackRate")}>
              <div className={classes.rateSheetTitle}>{t("detail.playbackRate")}</div>
              {PLAYBACK_RATES.map((rate) => (
                <button
                  key={rate}
                  type="button"
                  role="menuitemradio"
                  aria-checked={rate === playbackRate}
                  className={classes.rateSheetItem}
                  data-active={rate === playbackRate ? "true" : undefined}
                  onClick={() => {
                    applyPlaybackRate(rate);
                    closeRateSheet();
                  }}
                >
                  {`${rate}x`}
                </button>
              ))}
            </div>
          </>
        ) : null}
        {contextMenu != null ? (
          <ContextMenu
            anchor={contextMenu}
            seekable={seekable}
            readSeconds={readSeconds}
            onComment={onComment ?? null}
            longPressReleaseAt={longPressReleaseAtRef}
            onClose={closeContextMenu}
          />
        ) : null}
        {/* 调整提示: 键盘调音量 / 静音与触屏竖直滑动 (音量或亮度) 时显示.
          画面内浮层 (本层、跳转提示、倍速徽标、右键菜单) 都留在控制器内 — 全屏只渲染控制器子树, 移至控制器外会随
          全屏消失 — 显隐只由状态决定, 不随控制条的自动隐藏消失. */}
        {hud != null ? (
          <div className={classes.volumeIndicatorLayer}>
            <div className={classes.volumeIndicator} role="status" aria-live="polite">
              {hud.kind === "volume" ? (
                hud.level === 0 ? (
                  <IconVolumeOff size={16} />
                ) : (
                  <IconVolume size={16} />
                )
              ) : (
                <IconSun size={16} />
              )}
              <div className={classes.volumeIndicatorBar}>
                <div
                  className={classes.volumeIndicatorFill}
                  style={{ width: `${Math.round(hud.level * 100)}%` }}
                />
              </div>
              <span>
                {hud.kind === "volume" && hud.level === 0
                  ? t("detail.playbackMuted")
                  : `${Math.round(hud.level * 100)}%`}
              </span>
            </div>
          </div>
        ) : null}
        {/* 按住加速的标记: 触屏长按与键盘按住都会设置, 从菜单里选的倍速不显示. 箭头为装饰, 闪烁见样式表. */}
        {speedHold ? (
          <div className={classes.speedBadgeLayer}>
            <div className={classes.speedBadge} role="status" aria-live="polite">
              {`${HOLD_SEEK_RATE}×`}
              <span className={classes.speedBadgeArrows} aria-hidden="true">
                <IconChevronRight className={classes.speedBadgeArrow} size={16} stroke={2.5} />
                <IconChevronRight className={classes.speedBadgeArrow} size={16} stroke={2.5} />
              </span>
            </div>
          </div>
        ) : null}
        {/* 横滑拖进度: 目标时间 (偏移) / 总长度. */}
        {seekPreview != null ? (
          <div className={classes.volumeIndicatorLayer}>
            <div
              className={`${classes.volumeIndicator} ${classes.gestureIndicator}`}
              role="status"
              aria-live="polite"
            >
              {formatSeekPreview(seekPreview)}
            </div>
          </div>
        ) : null}
      </MediaController>
    </>
  );
}
