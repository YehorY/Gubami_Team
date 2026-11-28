import type { Metadata } from "next";
import { Guide } from "@/components/Guide";

export const metadata: Metadata = {
  title: "Guide · Fraud investigation",
  description: "How to read an investigation, review a finding and send an accusation",
};

export default function GuidePage() {
  return <Guide />;
}
