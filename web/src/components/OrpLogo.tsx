export function CvsthraLogo({ className = "h-7 w-7" }: { className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      fill="none"
      className={className}
      aria-hidden="true"
    >
      <path
        d="M23.5 9.25H13.75C9.74594 9.25 6.5 12.2721 6.5 16C6.5 19.7279 9.74594 22.75 13.75 22.75H23.5"
        stroke="currentColor"
        strokeWidth="3.2"
        strokeLinecap="round"
      />
      <path
        d="M14.5 16H17.25"
        stroke="currentColor"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeOpacity="0.45"
      />
      <circle cx="22.75" cy="16" r="3.1" fill="#6366F1" />
    </svg>
  );
}

/** Backward-compatible export alias preserved during Gate 0.1F.2 transition. */
export const OrpLogo = CvsthraLogo;
