import type { Metadata } from "next";
import Home from "@/views/Home";
import { absoluteUrl } from "@/lib/site";

export const metadata: Metadata = {
  alternates: {
    canonical: absoluteUrl("/"),
    languages: { en: absoluteUrl("/"), "x-default": absoluteUrl("/") },
  },
};

export default function HomePage() {
  return <Home />;
}
