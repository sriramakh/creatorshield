import type { Metadata } from "next";
import { LandingPage } from "@/components/landing/LandingPage";
import { BRAND } from "@/lib/brand";

export const metadata: Metadata = {
  title: { absolute: `${BRAND.name} — catch the strike before you post` },
  description:
    "Pre-publication policy, copyright and disclosure review for YouTube, Instagram Reels and TikTok, with timestamped evidence and citations to official rules.",
};

export default function Home() {
  return <LandingPage />;
}
