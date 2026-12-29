/** Covers the page when the app no longer answers, so that old figures are not read as current. */
export default function NotRunning({ computer }: { computer: string }) {
  return (
    <div
      role="alert"
      className="fixed inset-0 z-90 flex flex-col items-center justify-center gap-2 bg-[#05070b] p-6 text-center"
    >
      <h2 className="font-display text-xl font-bold text-white">
        Solid Engine is not running on {computer}
      </h2>
      <p className="text-sm text-slate-400">
        Start it with the Solid Engine shortcut. This page comes back by itself once it runs.
      </p>
    </div>
  );
}
