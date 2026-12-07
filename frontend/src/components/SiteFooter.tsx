import Link from "next/link";
import { ShieldAlert } from "lucide-react";

export function SiteFooter() {
  return (
    <footer className="border-t border-zinc-800/80 bg-zinc-950/80">
      <div className="mx-auto flex max-w-4xl flex-col gap-4 px-4 py-6 sm:flex-row sm:items-center sm:justify-between">
        <p className="flex items-center gap-2 text-xs text-zinc-300">
          <ShieldAlert className="h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <span>Only download content you own or have permission to save.</span>
        </p>

        <nav aria-label="Legal" className="flex items-center gap-5 text-xs text-zinc-400">
          <Link href="/terms" className="hover:text-zinc-100 focus-visible:outline-emerald-400">
            Terms
          </Link>
          <Link href="/privacy" className="hover:text-zinc-100 focus-visible:outline-emerald-400">
            Privacy
          </Link>
          <Link href="/dmca" className="hover:text-zinc-100 focus-visible:outline-emerald-400">
            DMCA / Takedown
          </Link>
        </nav>
      </div>
    </footer>
  );
}
