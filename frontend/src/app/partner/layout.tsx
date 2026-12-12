import type { Metadata } from "next";

// The partner programme is Caegis Club, so its pages carry the Caegis name rather than the app's.
export const metadata: Metadata = {
  title: { default: "Caegis Club partners", template: "%s · Caegis" },
  description: "Caegis Club partner programme: refer creators to Caegis and earn up to 30% of what they pay.",
};

export default function PartnerLayout({ children }: LayoutProps<"/partner">) {
  return children;
}
