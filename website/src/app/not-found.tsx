import Link from "next/link";

export default function NotFound() {
  return (
    <main className="flex min-h-[60vh] flex-col items-center justify-center gap-4 px-6 text-center">
      <h1 className="font-newsreader text-3xl font-semibold text-(--color-text) sm:text-4xl">
        404 — Page not found
      </h1>
      <p className="font-inter max-w-md text-sm text-(--color-text-tertiary)">
        The page you are looking for doesn&apos;t exist or has been moved.
      </p>
      <Link
        href="/"
        className="font-inter mt-2 text-sm font-medium text-(--color-primary) hover:underline"
      >
        Back to home
      </Link>
    </main>
  );
}
