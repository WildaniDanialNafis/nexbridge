import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "NexBridge — Remote Development Workspace",
  description: "Manage local Git repositories and run approved project commands from your phone.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
