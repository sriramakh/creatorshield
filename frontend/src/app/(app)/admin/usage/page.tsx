import type { Metadata } from "next";
import { AdminUsage } from "@/components/AdminUsage";

export const metadata: Metadata = { title: "Usage and costs" };

export default function Page() {
  return <AdminUsage />;
}
