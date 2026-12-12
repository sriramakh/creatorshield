import type { Metadata } from "next";
import { PartnerVerifyPage } from "@/components/partner/PartnerAuth";

export const metadata: Metadata = { title: "Partner sign-in", referrer: "no-referrer" };

export default function Page() {
  return <PartnerVerifyPage />;
}
