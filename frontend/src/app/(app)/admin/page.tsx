import type { Metadata } from "next";
import { AdminPage } from "@/components/AdminPage";

export const metadata: Metadata = { title: "Accounts" };

export default function Page() {
  return <AdminPage />;
}
