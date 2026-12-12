import type { Metadata } from "next";
import { PartnerDashboard } from "@/components/partner/PartnerDashboard";

export const metadata: Metadata = { title: "Caegis Club partner dashboard" };

export default function Page() {
  return <PartnerDashboard />;
}
