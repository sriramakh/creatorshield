import type { Metadata } from "next";
import { PartnerDashboard } from "@/components/partner/PartnerDashboard";

export const metadata: Metadata = { title: { absolute: "Caegis Club partner dashboard · Caegis" } };

export default function Page() {
  return <PartnerDashboard />;
}
