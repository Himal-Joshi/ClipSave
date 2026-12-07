import Link from "next/link";

export default function DmcaPage() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 px-4 py-12">
      <h1 className="text-2xl font-bold text-zinc-50">DMCA &amp; Takedown Notice</h1>
      <p className="text-sm leading-relaxed text-zinc-300">
        ClipSave does not host or index media libraries. Files are processed transiently on user
        request and automatically purged within 30 minutes or immediately after download.
      </p>
      <p className="text-sm leading-relaxed text-zinc-300">
        Only download content you own or have permission to save. Operators deploying ClipSave should
        configure a designated DMCA contact address in their public deployment documentation.
      </p>
      <Link href="/" className="mt-4 text-sm text-emerald-400 hover:underline">
        &larr; Back to ClipSave
      </Link>
    </main>
  );
}
