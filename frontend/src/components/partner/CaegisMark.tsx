import Link from "next/link";
import { cn } from "@/lib/cn";
import { CaegisLogo } from "../shell/CaegisLogo";

/** The Caegis logo linking to the partner programme page (used on the partner and newsletter pages). */
export function CaegisMark({ href = "https://caegis.club/partners", className }: { href?: string; className?: string }) {
  return (
    <Link href={href} className={cn("flex items-center rounded-[6px] text-ink", className)} aria-label="Caegis">
      <CaegisLogo />
    </Link>
  );
}
