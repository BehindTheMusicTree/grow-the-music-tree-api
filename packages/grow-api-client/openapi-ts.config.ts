import { readFileSync } from "node:fs";
import { defineConfig } from "@hey-api/openapi-ts";
import { parse } from "yaml";
import { prepareSpec, type Document } from "./prepare-spec.js";

const document = parse(readFileSync(new URL("../../openapi.yaml", import.meta.url), "utf8")) as Document;

export default defineConfig({
  input: prepareSpec(document),
  output: { path: "src/generated", importFileExtension: ".js" },
  plugins: [
    "@hey-api/typescript",
    {
      name: "zod",
      version: 4,
      dates: { offset: true },
      $resolvers: {
        object(ctx) {
          // Archived documents declare both required fields and arbitrary stored metadata.
          if (ctx.schema.properties && ctx.schema.additionalProperties?.type === "unknown") {
            return ctx.$(ctx.symbols.z).attr("looseObject").call(ctx.nodes.shape(ctx));
          }
        },
      },
    },
  ],
});
