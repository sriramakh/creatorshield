import type { Metadata } from "next";
import { Suspense } from "react";
import { PartnerLoginPage } from "@/components/partner/PartnerAuth";

export const metadata: Metadata = { title: "Partner sign-in" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <PartnerLoginPage />
    </Suspense>
  );
}
