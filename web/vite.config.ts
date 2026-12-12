/// <reference types="node" />

import { readFileSync } from "node:fs";
import { defineConfig, type Plugin } from "vite";
import tailwind from "@tailwindcss/vite";

const licenseFile = "licenses.md";

const tailwindLicense: Plugin = {
  name: "tailwind-css-license",
  apply: "build",
  generateBundle: {
    order: "post",
    handler(_, bundle) {
      // Vite's license report tracks JavaScript modules. Tailwind ships CSS here.
      const report = bundle[licenseFile];
      if (report?.type !== "asset" || typeof report.source !== "string") {
        this.error(`Expected Vite to generate ${licenseFile}`);
      }
      const manifestPath = import.meta.resolve("tailwindcss/package.json");
      const { name, version, license } = JSON.parse(
        readFileSync(new URL(manifestPath), "utf8"),
      );
      const text = readFileSync(new URL("LICENSE", manifestPath), "utf8");
      report.source += `\n## ${name} - ${version} (${license})\n\n${text}`;
    },
  },
};

export default defineConfig({
  base: "./",
  plugins: [tailwind(), tailwindLicense],
  build: {
    outDir: "../src/echomemo/static",
    emptyOutDir: true,
    license: { fileName: licenseFile },
  },
});
