/**
 * web/: Next.js App Router client.
 * The transcript, voice controls, waveforms, and observability drawer live here.
 * This app renders server events. It does not decide policy.
 */
import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "Northstar Support",
  description: "Customer support chat with live steps and a trace drawer.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
