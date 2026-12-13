import fs from "node:fs";
import path from "node:path";
import { register } from "node:module";
import { pathToFileURL } from "node:url";

const loaderSource = `
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const dashboardRoot = ${JSON.stringify(path.resolve("apps/dashboard"))};
const require = createRequire(path.join(dashboardRoot, "package.json"));
const srcRoot = path.join(dashboardRoot, "src");
const ts = require(path.join(dashboardRoot, "node_modules", "typescript"));

const EXTENSIONS = [".ts", ".tsx", ".js", ".mjs"];

function resolveFileCandidate(basePath) {
  if (fs.existsSync(basePath) && fs.statSync(basePath).isFile()) {
    return basePath;
  }
  for (const ext of EXTENSIONS) {
    const withExt = basePath + ext;
    if (fs.existsSync(withExt) && fs.statSync(withExt).isFile()) {
      return withExt;
    }
  }
  for (const ext of EXTENSIONS) {
    const indexFile = path.join(basePath, "index" + ext);
    if (fs.existsSync(indexFile) && fs.statSync(indexFile).isFile()) {
      return indexFile;
    }
  }
  return null;
}

export async function resolve(specifier, context, nextResolve) {
  if (specifier === "next/link") {
    return {
      shortCircuit: true,
      url: "virtual:next-link",
    };
  }
  if (specifier === "next/navigation") {
    return {
      shortCircuit: true,
      url: "virtual:next-navigation",
    };
  }

  if (specifier.startsWith("@/")) {
    const target = resolveFileCandidate(path.join(srcRoot, specifier.slice(2)));
    if (target) {
      return {
        shortCircuit: true,
        url: pathToFileURL(target).href,
      };
    }
  }

  if (
    (specifier.startsWith("./") || specifier.startsWith("../")) &&
    context.parentURL &&
    context.parentURL.startsWith("file:")
  ) {
    const parentDir = path.dirname(fileURLToPath(context.parentURL));
    const target = resolveFileCandidate(path.resolve(parentDir, specifier));
    if (target) {
      return {
        shortCircuit: true,
        url: pathToFileURL(target).href,
      };
    }
  }

  if (context.parentURL && context.parentURL.startsWith("virtual:")) {
    return nextResolve(specifier, {
      ...context,
      parentURL: pathToFileURL(path.join(dashboardRoot, "package.json")).href,
    });
  }

  return nextResolve(specifier, context);
}

export async function load(url, context, nextLoad) {
  if (url === "virtual:next-link") {
    return {
      shortCircuit: true,
      format: "module",
      source: \`
        import React from "react";
        export default function Link({ href, children, ...props }) {
          return React.createElement("a", { href, ...props }, children);
        }
      \`,
    };
  }

  if (url === "virtual:next-navigation") {
    return {
      shortCircuit: true,
      format: "module",
      source: \`
        export function usePathname() {
          return globalThis.__TEST_NEXT_PATHNAME__ ?? "/outreach";
        }
        export function useRouter() {
          return {
            replace: (target) => {
              if (Array.isArray(globalThis.__TEST_ROUTER_REPLACE_CALLS__)) {
                globalThis.__TEST_ROUTER_REPLACE_CALLS__.push(target);
              }
            },
            push: () => {},
          };
        }
      \`,
    };
  }

  if (url.endsWith(".ts") || url.endsWith(".tsx")) {
    const filePath = fileURLToPath(url);
    const sourceText = fs.readFileSync(filePath, "utf8");
    const isTsx = url.endsWith(".tsx");
    const result = ts.transpileModule(sourceText, {
      fileName: filePath,
      compilerOptions: {
        target: ts.ScriptTarget.ES2022,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        jsx: isTsx ? ts.JsxEmit.ReactJSX : ts.JsxEmit.Preserve,
        esModuleInterop: true,
        sourceMap: false,
      },
    });
    return {
      shortCircuit: true,
      format: "module",
      source: result.outputText,
    };
  }

  return nextLoad(url, context);
}
`;

const encoded = "data:text/javascript;base64," + Buffer.from(loaderSource, "utf8").toString("base64");
register(encoded, pathToFileURL("./"));
