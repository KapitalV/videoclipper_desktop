/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          950: "#07090f",
          900: "#0b0f1a",
          850: "#10141f",
          800: "#151b2b",
          700: "#1f2739",
          600: "#2c374d",
        },
        bolt: {
          DEFAULT: "#22c55e",
          dim: "#15803d",
          glow: "rgba(34, 197, 94, 0.35)",
        },
      },
      fontFamily: {
        display: ["Inter", "Segoe UI", "system-ui", "sans-serif"],
      },
      boxShadow: {
        panel: "0 8px 32px rgba(0, 0, 0, 0.45)",
        bolt: "0 0 24px rgba(34, 197, 94, 0.18)",
      },
    },
  },
  plugins: [],
};
