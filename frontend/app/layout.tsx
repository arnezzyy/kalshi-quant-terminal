import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { LiveProvider } from "@/lib/useLive";
import Nav from "@/components/Nav";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Kalshi Quant Terminal",
  description: "Hourly crypto prediction-market research & paper-trading workstation",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} dark`}>
      <body className="min-h-screen font-sans antialiased">
        <LiveProvider>
          <Nav />
          <main className="mx-auto max-w-[1800px] p-3">{children}</main>
        </LiveProvider>
      </body>
    </html>
  );
}
