import Link from "next/link";
import { BRAND } from "@/lib/brand";
import { cn } from "@/lib/cn";
import { CaegisLogo } from "./CaegisLogo";

/** The Caegis logo, linking home. `compact` shows the shield only (collapsed sidebar). */
export function BrandMark({
  href = "/dashboard",
  compact = false,
  className,
}: {
  href?: string;
  compact?: boolean;
  className?: string;
}) {
  return (
    <Link href={href} className={cn("flex min-w-0 items-center rounded-[6px] text-ink", className)} aria-label={`${BRAND.name} home`}>
      <CaegisLogo compact={compact} />
    </Link>
  );
}
