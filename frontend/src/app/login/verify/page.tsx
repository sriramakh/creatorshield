import type { Metadata } from "next";
import { Suspense } from "react";
import { VerifyLinkPage } from "@/components/auth/LoginPage";

export const metadata: Metadata = { title: "Sign in", referrer: "no-referrer" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <VerifyLinkPage />
    </Suspense>
  );
}
