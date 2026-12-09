import { ActionIcon, Box } from "@mantine/core";
import { IconChevronLeft, IconChevronRight } from "@tabler/icons-react";
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";

import { BlurFrame } from "@/components/media/blur-frame";
import { FanartLightbox } from "@/components/media/fanart-lightbox";

export interface CarouselSlide {
  key: string;
  /** 已过代理的图片地址; 留空则由 ``children`` 接管这一屏 (例如预告片). */
  src?: string;
  /** 点开后灯箱用的原图, 通常是不带叠加处理的地址. */
  lightboxSrc?: string;
  /** 点击这一屏时触发; 与 ``lightboxSrc`` 二选一. */
  onActivate?: () => void;
  label: string;
  children?: ReactNode;
}

export interface MediaCarouselProps {
  slides: CarouselSlide[];
  /** 各屏共用同一个盒子比例, 切换时不跳高度. */
  aspect?: string;
  blur?: number;
}

/** 判定为横向滑动的最小位移; 更小的位移当点击处理. */
const SWIPE_MIN_PX = 40;

/**
 * 预告片 / 海报 / 封面 多屏轮播.
 *
 * 左右箭头与触摸滑动切换, 首尾循环. 各屏共用一个盒子: 竖版海报以模糊底加完整画面塞进
 * 横版盒子, 想看细节点开灯箱 —— 灯箱取原图, 不带叠加处理.
 */
export function MediaCarousel({ slides, aspect = "16 / 9", blur = 20 }: MediaCarouselProps) {
  const [index, setIndex] = useState(0);
  const [lightboxPosition, setLightboxPosition] = useState<number | null>(null);
  const swipeStart = useRef<{ id: number; x: number; y: number } | null>(null);

  const count = slides.length;
  const goTo = useCallback(
    (step: number) => {
      if (count === 0) return;
      setIndex((i) => (i + step + count) % count);
    },
    [count],
  );

  // 灯箱的图集只含带原图的屏, 位置要单独算, 否则点海报会打开到别的图.
  const lightboxImages = useMemo(
    () => slides.map((slide) => slide.lightboxSrc).filter((src): src is string => Boolean(src)),
    [slides],
  );
  const positionOf = useCallback(
    (slideIndex: number) => slides.slice(0, slideIndex).filter((slide) => slide.lightboxSrc).length,
    [slides],
  );

  if (count === 0) return null;

  function activate(slideIndex: number) {
    const slide = slides[slideIndex];
    if (!slide) return;
    if (slide.onActivate) {
      slide.onActivate();
      return;
    }
    if (slide.lightboxSrc) setLightboxPosition(positionOf(slideIndex));
  }

  function onPointerDown(event: React.PointerEvent<HTMLDivElement>) {
    swipeStart.current = { id: event.pointerId, x: event.clientX, y: event.clientY };
  }

  function onPointerUp(event: React.PointerEvent<HTMLDivElement>) {
    const start = swipeStart.current;
    swipeStart.current = null;
    if (!start || start.id !== event.pointerId) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    if (Math.abs(dx) < SWIPE_MIN_PX || Math.abs(dx) <= Math.abs(dy)) return;
    goTo(dx > 0 ? -1 : 1);
  }

  return (
    <Box
      style={{
        position: "relative",
        width: "100%",
        aspectRatio: aspect,
        borderRadius: "var(--mantine-radius-md)",
        overflow: "hidden",
        touchAction: "pan-y",
      }}
      onPointerDown={onPointerDown}
      onPointerUp={onPointerUp}
    >
      {/* 横向轨道: 每屏占满宽度, 靠 translateX 滑动, 切换有过渡而不是硬切. */}
      <Box
        style={{
          display: "flex",
          width: "100%",
          height: "100%",
          transform: `translateX(-${index * 100}%)`,
          transition: "transform 280ms cubic-bezier(0.32, 0.72, 0, 1)",
          willChange: "transform",
        }}
      >
        {slides.map((slide, i) => (
          <Box
            key={slide.key}
            aria-hidden={i !== index}
            style={{ flex: "0 0 100%", height: "100%", position: "relative" }}
          >
            {slide.src != null ? (
              <BlurFrame
                src={slide.src}
                alt={slide.label}
                blur={blur}
                radius="0"
                style={{
                  width: "100%",
                  height: "100%",
                  cursor: slide.onActivate || slide.lightboxSrc ? "zoom-in" : "default",
                }}
                overlay={
                  <Box
                    component="button"
                    type="button"
                    tabIndex={i === index ? 0 : -1}
                    aria-label={slide.label}
                    onClick={() => activate(i)}
                    style={{
                      position: "absolute",
                      inset: 0,
                      padding: 0,
                      border: "none",
                      background: "none",
                      cursor: "inherit",
                    }}
                  />
                }
              />
            ) : (
              <Box style={{ width: "100%", height: "100%" }}>{slide.children}</Box>
            )}
          </Box>
        ))}
      </Box>

      {count > 1 && (
        <>
          <CarouselArrow side="left" onClick={() => goTo(-1)} />
          <CarouselArrow side="right" onClick={() => goTo(1)} />
        </>
      )}

      {lightboxPosition != null && lightboxImages.length > 0 && (
        <FanartLightbox
          images={lightboxImages}
          initialIndex={lightboxPosition}
          onClose={() => setLightboxPosition(null)}
        />
      )}
    </Box>
  );
}

function CarouselArrow({ side, onClick }: { side: "left" | "right"; onClick: () => void }) {
  const Icon = side === "left" ? IconChevronLeft : IconChevronRight;
  return (
    <ActionIcon
      variant="filled"
      color="dark"
      radius="xl"
      size={32}
      aria-label={side === "left" ? "上一张" : "下一张"}
      onClick={onClick}
      style={{
        position: "absolute",
        top: "50%",
        left: side === "left" ? 8 : undefined,
        right: side === "right" ? 8 : undefined,
        transform: "translateY(-50%)",
        opacity: 0.72,
        zIndex: 2,
      }}
    >
      <Icon size={20} />
    </ActionIcon>
  );
}
