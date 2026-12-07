import type { Metadata } from "next";
import { headers } from "next/headers";
import Link from "next/link";
import "./globals.css";
import { SiteFooter } from "@/components/SiteFooter";

export const metadata: Metadata = {
  title: "ClipSave — Open-Source Media Downloader & Converter",
  description:
    "Privacy-first open-source media downloader and converter. Only download content you own or have permission to save.",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Reading request headers opts SSR into per-request CSP nonce propagation in Next.js
  await headers();
  return (
    <html lang="en" className="dark">
      <body className="flex min-h-screen flex-col bg-zinc-950 text-zinc-100 antialiased">
        <header className="border-b border-zinc-800/80 bg-zinc-950/90 backdrop-blur">
          <div className="mx-auto flex max-w-4xl items-center justify-between px-4 py-4">
            <Link
              href="/"
              className="text-lg font-bold tracking-tight text-zinc-50 hover:text-emerald-400 focus-visible:outline-emerald-400"
            >
              Clip<span className="text-emerald-400">Save</span>
            </Link>
            <span className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-400">
              Open Source
            </span>
          </div>
        </header>
        {children}
        <SiteFooter />
      </body>
    </html>
  );
}
