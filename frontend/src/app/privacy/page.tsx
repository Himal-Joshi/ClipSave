import Link from "next/link";

export default function PrivacyPage() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 px-4 py-12">
      <h1 className="text-2xl font-bold text-zinc-50">Privacy Policy</h1>
      <p className="text-sm leading-relaxed text-zinc-300">
        ClipSave does not collect user accounts, store browser cookies, or retain media files past
        the active job lifetime.
      </p>
      <p className="text-sm leading-relaxed text-zinc-300">
        Converted files are stored ephemerally in isolated temporary directories and deleted
        immediately after the first completed download or upon 30-minute link expiration. Server
        logs redact query strings, tokens, and credentials.
      </p>
      <Link href="/" className="mt-4 text-sm text-emerald-400 hover:underline">
        &larr; Back to ClipSave
      </Link>
    </main>
  );
}
