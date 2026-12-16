import { Box, type MantineStyleProp } from "@mantine/core";
import type { ReactNode } from "react";

import { ProxyImage } from "@/components/media/proxy-image";

export interface BlurFrameProps {
  /** 已经过代理的图片地址. */
  src: string;
  alt: string;
  /** 盒子高度; 不传则由调用方用 style 决定. */
  height?: number | string;
  width?: number | string;
  radius?: string;
  /** 模糊半径, 竖版图两侧留白大时可调大. */
  blur?: number;
  style?: MantineStyleProp;
  /** 叠在完整画面之上的附加内容 (徽标、播放键等). */
  overlay?: ReactNode;
}

/**
 * 模糊底 + 完整画面.
 *
 * 同一张图放大后铺满盒子并加高斯模糊, 完整画面以 ``contain`` 叠在上面. 竖版图放进横版
 * 盒子时不再被 ``cover`` 截断, 两侧由自身画面延伸出的模糊区填满, 看不出接缝.
 */
export function BlurFrame({
  src,
  alt,
  height,
  width,
  radius = "var(--mantine-radius-md)",
  blur = 16,
  style,
  overlay,
}: BlurFrameProps) {
  const fill = { width: "100%", height: "100%", display: "block" } as const;
  return (
    <Box
      style={{
        position: "relative",
        width,
        height,
        overflow: "hidden",
        borderRadius: radius,
        ...style,
      }}
    >
      <Box
        aria-hidden
        style={{
          ...fill,
          position: "absolute",
          inset: 0,
          backgroundImage: `url("${src}")`,
          backgroundSize: "cover",
          backgroundPosition: "center",
          // 放大一点, 免得模糊后边角透出底色.
          transform: "scale(1.2)",
          filter: `blur(${blur}px)`,
        }}
      />
      <ProxyImage
        src={src}
        alt={alt}
        referrerPolicy="no-referrer"
        style={{ ...fill, position: "relative", objectFit: "contain" }}
        placeholder={<span style={fill} aria-hidden />}
      />
      {overlay}
    </Box>
  );
}
