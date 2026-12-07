import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Support Ops Copilot",
  description: "Reference-architecture agent demo over invented seed data",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-white text-slate-900 antialiased">{children}</body>
    </html>
  );
}
