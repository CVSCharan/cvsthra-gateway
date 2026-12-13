export function DottedMeter({
  percent,
  activeClass = "bg-primary",
  title,
}: {
  percent: number;
  dots?: number;
  activeClass?: string;
  title?: string;
}) {
  const clamped = Math.max(0, Math.min(100, percent));
  return (
    <div
      title={title}
      className="relative h-2 w-full overflow-hidden rounded-full bg-muted"
      role="progressbar"
      aria-valuenow={clamped}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div
        className={`h-full rounded-full shadow-[inset_0_1px_0_rgba(255,255,255,0.25)] transition-all duration-300 ease-out ${activeClass}`}
        style={{ width: `${clamped}%` }}
      />
    </div>
  );
}
