export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "system-ui", "Segoe UI", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "Consolas", "monospace"],
      },
      colors: {
        brand: {
          50: "#FFF1F0", 100: "#FFE1DF", 200: "#FFC4C0", 300: "#FF9992", 400: "#FF6A60",
          500: "#FF2B2B", 600: "#EB2222", 700: "#C41A1A", 800: "#951414", 900: "#5E0D0D",
        },
        ink: "#111111",
        canvas: "#EDEDED",
        shell: "#F4F4F5",
        line: "#E7E7E7",
        mute: "#6B6B6B",
        danger: "#B42318",
        ok: "#12B76A",
        warn: "#F79009",
      },
      boxShadow: {
        card: "0 1px 2px rgba(17,17,17,0.03), 0 4px 16px -8px rgba(17,17,17,0.06)",
        pop: "0 16px 40px -12px rgba(17,17,17,0.22), 0 4px 10px -4px rgba(17,17,17,0.08)",
        float: "0 8px 28px -10px rgba(17,17,17,0.18)",
      },
      keyframes: {
        "slide-in": { from: { transform: "translateX(100%)" }, to: { transform: "translateX(0)" } },
        "fade-in": { from: { opacity: "0" }, to: { opacity: "1" } },
        "rise-in": { from: { opacity: "0", transform: "translateY(6px) scale(.98)" }, to: { opacity: "1", transform: "none" } },
      },
      animation: {
        "slide-in": "slide-in .22s cubic-bezier(.2,.8,.2,1)",
        "fade-in": "fade-in .15s ease-out",
        "rise-in": "rise-in .18s cubic-bezier(.2,.8,.2,1)",
      },
    },
  },
  plugins: [],
};
