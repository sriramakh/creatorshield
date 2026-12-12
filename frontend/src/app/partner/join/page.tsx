import type { Metadata } from "next";
import { Suspense } from "react";
import { PartnerJoinPage } from "@/components/partner/PartnerAuth";

export const metadata: Metadata = { title: "Become a Caegis Club partner" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <PartnerJoinPage />
    </Suspense>
  );
}
