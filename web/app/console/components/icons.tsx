/**
 * Console icon set, traced 1:1 from the v13 prototype's inline SVGs
 * (docs/product prototypes, v13 index.html). Stroke-based, 24x24 viewBox,
 * currentColor — sized per usage site exactly like the prototype markup.
 */

interface IconProps extends React.SVGProps<SVGSVGElement> {
  size?: number
}

function makeIcon(paths: React.ReactNode, defaultSize: number) {
  return function ConsoleIcon({ size = defaultSize, ...props }: IconProps) {
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        aria-hidden
        {...props}
      >
        {paths}
      </svg>
    )
  }
}

export const IconOverview = makeIcon(
  <>
    <rect x="3" y="3" width="7" height="9" rx="1.5" />
    <rect x="14" y="3" width="7" height="5" rx="1.5" />
    <rect x="14" y="12" width="7" height="9" rx="1.5" />
    <rect x="3" y="16" width="7" height="5" rx="1.5" />
  </>,
  17
)

export const IconChat = makeIcon(
  <path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z" />,
  17
)

export const IconBuild = makeIcon(
  <>
    <path d="M12 2 3 7v10l9 5 9-5V7l-9-5Z" />
    <path d="M3 7l9 5 9-5M12 12v10" />
  </>,
  17
)

export const IconExecute = makeIcon(<path d="m5 3 14 9-14 9V3Z" />, 17)

export const IconObserve = makeIcon(
  <path d="M3 12h4l2.5-7 4 14L16 12h5" />,
  17
)

export const IconGovern = makeIcon(
  <>
    <path d="M12 2 4.5 5v6c0 5 3.2 8.6 7.5 10 4.3-1.4 7.5-5 7.5-10V5L12 2Z" />
    <path d="m9 11.5 2 2 4-4.5" />
  </>,
  17
)

export const IconSettings = makeIcon(
  <>
    <circle cx="12" cy="12" r="3" />
    <path d="M19 12a7 7 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.4 2.6a7 7 0 0 0-2 1.2l-2.5-1-2 3.4 2 1.6a7 7 0 0 0 0 2.4l-2 1.6 2 3.4 2.5-1a7 7 0 0 0 2 1.2L10 21h4l.4-2.6a7 7 0 0 0 2-1.2l2.5 1 2-3.4-2-1.6c.06-.4.1-.8.1-1.2Z" />
  </>,
  17
)

export const IconDocs = makeIcon(
  <>
    <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V4a2 2 0 0 0-2-2H6.5A2.5 2.5 0 0 0 4 4.5v15Z" />
    <path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5" />
  </>,
  15
)

export const IconSun = makeIcon(
  <>
    <circle cx="12" cy="12" r="4" />
    <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
  </>,
  15
)

export const IconMoon = makeIcon(
  <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z" />,
  15
)

export const IconBell = makeIcon(
  <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.9 1.9 0 0 0 3.4 0" />,
  15
)

export const IconSearch = makeIcon(
  <>
    <circle cx="11" cy="11" r="7" />
    <path d="m20 20-3.5-3.5" />
  </>,
  13
)

export const IconChevronRight = makeIcon(<path d="m10 6 6 6-6 6" />, 13)

export const IconChevronLeft = makeIcon(<path d="m14 6-6 6 6 6" />, 13)

export const IconCheck = makeIcon(<path d="m5 12 5 5 9-11" />, 13)

export const IconBack = makeIcon(<path d="m15 18-6-6 6-6" />, 13)

export const IconCopy = makeIcon(
  <>
    <rect x="9" y="9" width="12" height="12" rx="2" />
    <path d="M5 15V5a2 2 0 0 1 2-2h10" />
  </>,
  13
)

export const IconReplay = makeIcon(<path d="M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6" />, 13)

export const IconExport = makeIcon(<path d="M12 3v12m0 0-4-4m4 4 4-4M4 21h16" />, 13)

export const IconPlus = makeIcon(<path d="M12 5v14M5 12h14" />, 13)

export const IconSend = makeIcon(<path d="m22 2-7 20-4-9-9-4 20-7Z" />, 13)

export const IconSort = makeIcon(<path d="m7 15 5 5 5-5M7 9l5-5 5 5" />, 12)

export const IconShieldX = makeIcon(
  <>
    <path d="M12 2 4.5 5v6c0 5 3.2 8.6 7.5 10 4.3-1.4 7.5-5 7.5-10V5L12 2Z" />
    <path d="M9.5 9.5l5 5M14.5 9.5l-5 5" />
  </>,
  12
)

export const IconWarnTriangle = makeIcon(<path d="M12 3 2 21h20L12 3ZM12 10v5M12 18.5v.5" />, 12)

export const IconFileMark = makeIcon(
  <>
    <path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7l-5-5Z" />
    <path d="M14 2v5h5" />
  </>,
  12
)

export const IconKey = makeIcon(
  <>
    <circle cx="8" cy="14" r="4" />
    <path d="m11 11 9-9M17 5l2.5 2.5" />
  </>,
  12
)

export const IconBot = makeIcon(
  <>
    <rect x="4" y="7" width="16" height="12" rx="2" />
    <path d="M12 7V4M8 12h.01M16 12h.01" />
  </>,
  12
)

/** The parametric two-slab mark; slab colours come from the brand tokens. */
export function IconLogo({ size = 24, ...props }: IconProps) {
  return (
    <svg viewBox="0 0 96 96" width={size} height={size} aria-label="SOIT" {...props}>
      <path d="M36 16 L56 16 L43 59 L23 59 Z" fill="var(--brand-blue-600)" />
      <path d="M52 38 L72 38 L59 81 L39 81 Z" fill="var(--brand-teal-500)" />
    </svg>
  )
}

/* ---------------------------------------------------------------------------
 * Side-panel link icons (prototype `.subnav a.sl svg`, 14px). Traced from the
 * v13 markup. Four of the panel's links reuse a rail icon whose path is already
 * identical there — overview, chat, runs and policies — so only the rest are
 * defined here.
 * ------------------------------------------------------------------------- */

export const IconNavAgents = makeIcon(
  <>
    <rect x="4" y="7" width="16" height="12" rx="2" />
    <path d="M12 7V4M8 12h.01M16 12h.01M9 16h6" />
  </>,
  14
)

export const IconNavWorkflows = makeIcon(
  <>
    <rect x="3" y="3" width="6" height="6" rx="1.5" />
    <rect x="15" y="15" width="6" height="6" rx="1.5" />
    <path d="M9 6h6a3 3 0 0 1 3 3v3M15 18H9a3 3 0 0 1-3-3V9" />
  </>,
  14
)

export const IconNavKnowledge = makeIcon(
  <>
    <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V4a2 2 0 0 0-2-2H6.5A2.5 2.5 0 0 0 4 4.5v15Z" />
    <path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5" />
  </>,
  14
)

export const IconNavPlugins = makeIcon(
  <path d="M9 7V3M15 7V3M8 7h8a1 1 0 0 1 1 1v3a5 5 0 0 1-5 5h0a5 5 0 0 1-5-5V8a1 1 0 0 1 1-1ZM12 16v5" />,
  14
)

export const IconNavModels = makeIcon(
  <>
    <circle cx="12" cy="12" r="3.5" />
    <path d="M12 2v3.5M12 18.5V22M2 12h3.5M18.5 12H22M5 5l2.5 2.5M16.5 16.5 19 19M19 5l-2.5 2.5M7.5 16.5 5 19" />
  </>,
  14
)

export const IconNavTasks = makeIcon(
  <path d="m4 4.5 2 2 3-3.5M4 11.5l2 2 3-3.5M4 18.5l2 2 3-3.5M13 4.5h8M13 11.5h8M13 18.5h8" />,
  14
)

export const IconNavSchedules = makeIcon(
  <>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3 3" />
  </>,
  14
)

export const IconNavEvents = makeIcon(
  <path d="M13 2 4.5 13H11l-1 9L18.5 11H12l1-9Z" />,
  14
)

export const IconNavTraces = makeIcon(
  <path d="M3 5h12M7 12h12M5 19h10" strokeLinecap="round" />,
  14
)

export const IconNavEvaluations = makeIcon(
  <>
    <path d="m4 6 1.8 1.8L9 4.5M4 14l1.8 1.8L9 12.5" />
    <path d="M13 6h7M13 14h7M13 18h5" strokeLinecap="round" />
  </>,
  14
)

export const IconNavCosts = makeIcon(
  <>
    <path d="M6 3h12v18l-2-1.5-2 1.5-2-1.5-2 1.5-2-1.5L6 21V3Z" />
    <path d="M9 8h6M9 12h6M9 16h3" strokeLinecap="round" />
  </>,
  14
)

export const IconNavApprovals = makeIcon(
  <>
    <circle cx="12" cy="12" r="9" />
    <path d="m8.5 12.5 2.5 2.5 5-5.5" />
  </>,
  14
)

export const IconNavAudit = makeIcon(
  <>
    <path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7l-5-5Z" />
    <path d="M14 2v5h5M9 13h6M9 17h4" />
  </>,
  14
)

export const IconNavAccess = makeIcon(
  <>
    <rect x="4" y="10" width="16" height="10" rx="2" />
    <path d="M8 10V7a4 4 0 0 1 8 0v3" />
  </>,
  14
)

export const IconNavSecrets = makeIcon(
  <>
    <circle cx="8" cy="14" r="4" />
    <path d="m11 11 9-9M17 5l2.5 2.5M14 8l2 2" />
  </>,
  14
)

export const IconNavBudgets = makeIcon(
  <>
    <path d="M4 18a8 8 0 1 1 16 0" />
    <path d="m12 18 4-5M4 18h16" />
  </>,
  14
)

/** Calls crossing one line in both directions: the gateway. */
export const IconNavGateway = makeIcon(
  <>
    <path d="M12 3v18" />
    <path d="M3 9h6m-2.5-2.5L9 9l-2.5 2.5" />
    <path d="M21 15h-6m2.5-2.5L15 15l2.5 2.5" />
  </>,
  14
)
