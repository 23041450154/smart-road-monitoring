"use client";

import { useEffect, useRef, useState } from "react";
import { getStreamUrl } from "@/lib/api";

interface LiveCameraStreamProps {
  cameraId: number;
  alt: string;
  className?: string;
  onStatusChange?: (hasError: boolean) => void;
}

type MediaSourceCtor = typeof MediaSource;

const PREFERRED_CODECS = [
  'video/mp4; codecs="avc1.42C01F"',
  'video/mp4; codecs="avc1.42E01E"',
  'video/mp4; codecs="avc1.4D401F"',
];

function resolveMseSupport(): { ctor: MediaSourceCtor; mime: string } | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    MediaSource?: MediaSourceCtor;
    ManagedMediaSource?: MediaSourceCtor;
  };
  const ctor = win.MediaSource ?? win.ManagedMediaSource;
  if (!ctor || typeof ctor.isTypeSupported !== "function") return null;
  for (const mime of PREFERRED_CODECS) {
    if (ctor.isTypeSupported(mime)) {
      return { ctor, mime };
    }
  }
  return null;
}

export function LiveCameraStream({
  cameraId,
  alt,
  className = "h-full w-full object-cover",
  onStatusChange,
}: LiveCameraStreamProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const statusCallbackRef = useRef(onStatusChange);
  useEffect(() => {
    statusCallbackRef.current = onStatusChange;
  }, [onStatusChange]);

  const [useMjpegFallback, setUseMjpegFallback] = useState(false);
  const [isConnecting, setIsConnecting] = useState(true);
  const [mjpegKey, setMjpegKey] = useState(0);
  const [retryNonce, setRetryNonce] = useState(0);

  // Reset state whenever cameraId changes via component key or effect cleanup
  useEffect(() => {
    if (useMjpegFallback) return;

    const mse = resolveMseSupport();
    if (!mse) {
      queueMicrotask(() => setUseMjpegFallback(true));
      return;
    }

    const video = videoRef.current;
    if (!video) return;

    const abortController = new AbortController();
    const mediaSource = new mse.ctor();
    const objectUrl = URL.createObjectURL(mediaSource);
    let sourceBuffer: SourceBuffer | null = null;
    const pendingChunks: ArrayBuffer[] = [];
    let closed = false;
    let firstFrameReceived = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let startupTimer: ReturnType<typeof setTimeout> | null = null;

    const syncLiveEdge = () => {
      if (closed || !video.buffered || video.buffered.length === 0) return;
      const start = video.buffered.start(0);
      const end = video.buffered.end(video.buffered.length - 1);
      const bufferedLen = end - start;
      if (video.currentTime < start) {
        try {
          // Start at the start of the live window so a ~1.2s jitter cushion builds smoothly
          video.currentTime = Math.max(start, end - 1.3);
        } catch {
          // ignore seek race while buffer updates
        }
      } else if (end - video.currentTime > 4.0) {
        try {
          // Chase live edge while preserving a ~1.5s jitter cushion to prevent micro-freezes
          video.currentTime = Math.max(start, end - 1.5);
        } catch {
          // ignore seek race while buffer updates
        }
      }
      if (video.paused && bufferedLen >= 0.6) {
        video.play().catch(() => {});
      }
    };

    const trimOldBuffer = () => {
      if (closed || !sourceBuffer || sourceBuffer.updating) return;
      if (!video.buffered || video.buffered.length === 0) return;
      const start = video.buffered.start(0);
      const end = video.buffered.end(video.buffered.length - 1);
      if (end - start > 12) {
        try {
          sourceBuffer.remove(start, end - 6);
        } catch {
          // ignore trim error
        }
      }
    };

    const pumpQueue = () => {
      if (closed || !sourceBuffer || sourceBuffer.updating) return;
      if (mediaSource.readyState !== "open") return;

      if (pendingChunks.length === 0) {
        syncLiveEdge();
        trimOldBuffer();
        return;
      }

      // If decoder stalled and accumulated >64 TCP chunks, reconnect cleanly to live IDR
      if (pendingChunks.length > 64) {
        pendingChunks.length = 0;
        abortController.abort();
        statusCallbackRef.current?.(true);
        reconnectTimer = setTimeout(() => {
          if (!closed) setRetryNonce((n) => n + 1);
        }, 800);
        return;
      }

      const next = pendingChunks.shift();
      if (!next) return;
      try {
        sourceBuffer.appendBuffer(next);
      } catch (err) {
        if (err instanceof DOMException && err.name === "QuotaExceededError") {
          pendingChunks.unshift(next);
          if (video.buffered.length > 0 && !sourceBuffer.updating) {
            const start = video.buffered.start(0);
            const end = video.buffered.end(video.buffered.length - 1);
            if (end - start > 2) {
              try {
                sourceBuffer.remove(start, end - 2);
                return;
              } catch {
                // fall through to reconnect
              }
            }
          }
        }
        if (!closed) {
          abortController.abort();
          statusCallbackRef.current?.(true);
          reconnectTimer = setTimeout(() => {
            if (!closed) setRetryNonce((n) => n + 1);
          }, 1200);
        }
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        syncLiveEdge();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    // Fallback to MJPEG if H.264 stream fails to produce video within 10s
    startupTimer = setTimeout(() => {
      if (!closed && !firstFrameReceived) {
        abortController.abort();
        setUseMjpegFallback(true);
      }
    }, 10_000);

    const handleSourceOpen = async () => {
      if (closed || mediaSource.readyState !== "open") return;
      try {
        sourceBuffer = mediaSource.addSourceBuffer(mse.mime);
        sourceBuffer.mode = "segments";
      } catch {
        setUseMjpegFallback(true);
        return;
      }

      sourceBuffer.addEventListener("updateend", () => {
        if (!firstFrameReceived && video.buffered.length > 0) {
          firstFrameReceived = true;
          if (startupTimer) {
            clearTimeout(startupTimer);
            startupTimer = null;
          }
          setIsConnecting(false);
          statusCallbackRef.current?.(false);
        }
        syncLiveEdge();
        pumpQueue();
      });

      const streamUrl = `${getStreamUrl()}/api/cameras/${cameraId}/stream/fmp4?v=${retryNonce}`;
      try {
        const response = await fetch(streamUrl, {
          signal: abortController.signal,
          cache: "no-store",
        });

        // Graceful zero-downtime fallback if backend doesn't have /stream/fmp4 or ffmpeg disabled
        if (response.status === 404 || response.status === 503 || !response.body) {
          if (!closed) setUseMjpegFallback(true);
          return;
        }

        if (!response.ok) {
          throw new Error(`Stream HTTP ${response.status}`);
        }

        const reader = response.body.getReader();
        while (!closed) {
          const { done, value } = await reader.read();
          if (done) break;
          if (value && value.byteLength > 0) {
            const copy = value.slice().buffer;
            pendingChunks.push(copy);
            pumpQueue();
          }
        }

        if (!closed) {
          statusCallbackRef.current?.(true);
          reconnectTimer = setTimeout(() => {
            if (!closed) setRetryNonce((n) => n + 1);
          }, 1000);
        }
      } catch (err) {
        if (closed || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        statusCallbackRef.current?.(true);
        if (!firstFrameReceived) {
          setUseMjpegFallback(true);
        } else {
          reconnectTimer = setTimeout(() => {
            if (!closed) setRetryNonce((n) => n + 1);
          }, 1200);
        }
      }
    };

    mediaSource.addEventListener("sourceopen", handleSourceOpen, { once: true });
    video.src = objectUrl;
    video.play().catch(() => {});

    return () => {
      closed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (startupTimer) clearTimeout(startupTimer);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      abortController.abort();
      if (video) {
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      URL.revokeObjectURL(objectUrl);
    };
  }, [cameraId, retryNonce, useMjpegFallback]);

  if (useMjpegFallback) {
    return (
      <>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={`${getStreamUrl()}/api/cameras/${cameraId}/stream/video?v=${mjpegKey}`}
          alt={alt}
          width={640}
          height={360}
          className={className}
          onLoad={() => {
            setIsConnecting(false);
            statusCallbackRef.current?.(false);
          }}
          onError={() => {
            statusCallbackRef.current?.(true);
            setTimeout(() => setMjpegKey((k) => k + 1), 1500);
          }}
        />
      </>
    );
  }

  return (
    <>
      <video
        ref={videoRef}
        aria-label={alt}
        autoPlay
        muted
        playsInline
        disablePictureInPicture
        className={className}
        onPlaying={() => {
          setIsConnecting(false);
          statusCallbackRef.current?.(false);
        }}
      />
      {isConnecting && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-[#141812] text-xs font-medium text-[#c9f260]">
          Menghubungkan ke CCTV...
        </div>
      )}
    </>
  );
}
