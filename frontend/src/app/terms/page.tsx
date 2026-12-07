import Link from "next/link";

export default function TermsPage() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 px-4 py-12">
      <h1 className="text-2xl font-bold text-zinc-50">Terms of Use</h1>
      <p className="text-sm leading-relaxed text-zinc-300">
        Only download content you own or have explicit permission to save. ClipSave is provided for
        lawful personal archiving and conversion of publicly accessible media.
      </p>
      <p className="text-sm leading-relaxed text-zinc-300">
        You must not use ClipSave to circumvent access controls, DRM, paywalls, authentication
        gates, or platform rate limits.
      </p>
      <Link href="/" className="mt-4 text-sm text-emerald-400 hover:underline">
        &larr; Back to ClipSave
      </Link>
    </main>
  );
}
