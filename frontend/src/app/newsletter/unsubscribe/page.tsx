import type { Metadata } from "next";
import { NewsletterUnsubscribe } from "@/components/NewsletterUnsubscribe";

export const metadata: Metadata = {
  title: { absolute: "Unsubscribe · Caegis" },
  referrer: "no-referrer",
  robots: { index: false, follow: false },
};

export default function Page() {
  return <NewsletterUnsubscribe />;
}
