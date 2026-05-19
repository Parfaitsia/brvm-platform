import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "SIA BRVM Platform",
  description: "Plateforme d'aide à la décision d'investissement sur la BRVM",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="fr" className="dark">
      <body className="min-h-screen bg-zinc-950 text-zinc-100 antialiased">
        {children}
        <footer className="border-t border-zinc-800 bg-zinc-900/50 p-4 text-center text-xs text-zinc-500">
          ⚠️ Aide à la décision — pas un conseil en investissement personnalisé.
          L'investissement sur la BRVM comporte un risque de perte en capital.
        </footer>
      </body>
    </html>
  );
}
