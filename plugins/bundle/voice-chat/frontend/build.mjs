import { build } from "esbuild";
import less from "less";
import { mkdir, readFile, writeFile } from "node:fs/promises";

// The plugin loader imports one ESM file. Share the host's React tree and
// Ant Design context, and let the mounted panel own its stylesheet.
const shared = { react: "React", "react-dom": "ReactDOM", antd: "antd" };
const { outputFiles } = await build({
  entryPoints: ["src/index.tsx"],
  outfile: "../dist/index.js",
  format: "esm",
  target: "es2020",
  bundle: true,
  // Keep file-prefixed CSS class names distinct from other plugins.
  minifyWhitespace: true,
  minifySyntax: true,
  write: false,
  plugins: [
    {
      name: "qwenpaw",
      setup(builder) {
        builder.onLoad({ filter: /\.worklet\.js$/ }, async ({ path }) => ({
          contents: await readFile(path, "utf8"),
          loader: "text",
        }));
        builder.onResolve(
          { filter: /^(react|react-dom|antd)$/ },
          ({ path }) => ({
            path,
            namespace: "host",
          }),
        );
        builder.onLoad({ filter: /.*/, namespace: "host" }, ({ path }) => ({
          contents: `module.exports = window.QwenPaw.host.${shared[path]}`,
        }));
        builder.onLoad({ filter: /\.module\.less$/ }, async ({ path }) => ({
          contents: (await less.render(await readFile(path, "utf8"))).css,
          loader: "local-css",
        }));
      },
    },
  ],
});
const output = (ext) =>
  outputFiles.find((file) => file.path.endsWith(ext)).text;
await mkdir("../dist", { recursive: true });
await writeFile(
  "../dist/index.js",
  `const VOICE_STYLES = ${JSON.stringify(output(".css"))};\n${output(".js")}`,
);
