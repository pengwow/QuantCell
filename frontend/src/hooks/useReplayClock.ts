/**
 * useReplayClock — 回放播放引擎（rAF 时间积累器）。
 * 三处回放（行情 / 回测品种 / 组合）共用：每积累满一个 baseIntervalMs 调一次
 * onAdvance(n)。速度变化只影响推进速率、不重置位置（变速不断播）。
 */
import { useCallback, useEffect, useRef, useState } from 'react';

// 统一速度档位（2 的幂），三处回放共用；1x 时每步耗时 = baseIntervalMs
export const SPEED_OPTIONS = [0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128];

export interface UseReplayClockOptions {
  /** 1x 速度下一步的间隔（ms）。行情 / 回测 500，组合按 grid_step_ms 折算 */
  baseIntervalMs?: number;
  /** 初始速度（组合视角默认 32x） */
  initialSpeed?: number;
  /** 每积累满一个整步回调，n 为本帧应前进步数 */
  onAdvance: (n: number) => void;
}

export interface ReplayClock {
  isPlaying: boolean;
  speed: number;
  play: () => void;
  pause: () => void;
  /** 变速不断播 */
  setSpeed: (s: number) => void;
}

export function useReplayClock({
  baseIntervalMs = 500,
  initialSpeed = 1,
  onAdvance,
}: UseReplayClockOptions): ReplayClock {
  const [isPlaying, setIsPlaying] = useState(false);
  const [speed, setSpeedState] = useState(initialSpeed);

  // onAdvance / baseIntervalMs / speed 经 ref 转发：调用方常传内联箭头函数，
  // 若直接进依赖数组会让 rAF 循环随每次渲染重启（时间锚点丢失导致跳步）
  const advanceRef = useRef(onAdvance);
  advanceRef.current = onAdvance;
  const intervalRef = useRef(baseIntervalMs);
  intervalRef.current = baseIntervalMs;
  const speedRef = useRef(speed);
  speedRef.current = speed;

  useEffect(() => {
    if (!isPlaying) return;
    let raf = 0;
    let last = performance.now();
    let accum = 0; // 距上一整步的播放进度余数
    const tick = (now: number) => {
      // 后台标签 rAF 停转，回前台会产生巨大的帧间差：不封顶会一次性跳到数据尽头。
      // 封顶为两步时长，回台后从原位继续播（后台期间错过的进度不补算）
      const dt = Math.min(now - last, intervalRef.current * 2);
      last = now;
      accum += (dt * speedRef.current) / intervalRef.current;
      const whole = Math.floor(accum);
      if (whole > 0) {
        accum -= whole;
        advanceRef.current(whole);
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [isPlaying]);

  const play = useCallback(() => setIsPlaying(true), []);
  const pause = useCallback(() => setIsPlaying(false), []);
  const setSpeed = useCallback((s: number) => setSpeedState(s), []);

  return { isPlaying, speed, play, pause, setSpeed };
}
