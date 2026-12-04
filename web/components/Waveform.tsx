"use client";

import { useEffect, useRef } from "react";

/** Draws the live time-domain from an AnalyserNode. */
export function Waveform({ analyser, active }: { analyser: AnalyserNode | null; active: boolean }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) return;
    const samples = new Uint8Array(analyser?.fftSize ?? 256);
    let frame = 0;
    const draw = () => {
      frame = requestAnimationFrame(draw);
      const width = canvas.width;
      const height = canvas.height;
      context.clearRect(0, 0, width, height);
      context.strokeStyle = active ? "#0f6e64" : "#c8c0b2";
      context.lineWidth = 2;
      context.beginPath();
      if (!analyser) {
        context.moveTo(0, height / 2);
        context.lineTo(width, height / 2);
        context.stroke();
        return;
      }
      analyser.getByteTimeDomainData(samples);
      const step = width / samples.length;
      samples.forEach((value, index) => {
        const y = (value / 255) * height;
        if (index === 0) context.moveTo(0, y);
        else context.lineTo(index * step, y);
      });
      context.stroke();
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [analyser, active]);

  return <canvas ref={canvasRef} className="waveform" width={640} height={84} role="img" aria-label={active ? "Live audio waveform" : "Audio waveform idle"} />;
}
