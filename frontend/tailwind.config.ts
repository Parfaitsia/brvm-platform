import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        // Palette finance sobre dark-first
        bull: "#10b981",   // vert (BUY)
        bear: "#ef4444",   // rouge (SELL)
        neutral: "#6b7280", // gris (HOLD)
        accent: "#6366f1", // indigo
      },
    },
  },
  plugins: [],
};

export default config;
