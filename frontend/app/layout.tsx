import type { Metadata, Viewport } from "next";
import "@fontsource-variable/inter/wght.css";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "CAUSALIS · Urban Decision Intelligence & Traffic Simulation Platform",
  description:
    "CAUSALIS Urban Decision Intelligence & Traffic Simulation Platform for citywide Ahmedabad traffic closure, diversion, and hospital access analysis on the AMC road network.",
  icons: { icon: "./causalis-mark.svg" },
};
export const viewport: Viewport = { themeColor: "#f3f4ef" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="bg-[#f2f4ef] text-stone-900 antialiased">{children}</body>
    </html>
  );
}
