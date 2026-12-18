import type { IR } from "@hey-api/openapi-ts";

type Schema = boolean | SchemaObject;

interface SchemaObject {
  $ref?: string;
  type?: string | string[];
  enum?: unknown[];
  properties?: Record<string, Schema>;
  additionalProperties?: Schema;
  items?: Schema;
  prefixItems?: Schema[];
  maxItems?: number;
  allOf?: Schema[];
  anyOf?: Schema[];
  oneOf?: Schema[];
  if?: Schema;
  then?: Schema;
  else?: Schema;
}

interface Response {
  content?: Record<string, { schema?: Schema }>;
}

export interface Document extends Record<string, unknown> {
  openapi: string;
  paths: Record<string, Partial<Record<string, { responses?: Record<string, Response> }>>>;
  components: { schemas: Record<string, Schema> };
}

const componentPrefix = "#/components/schemas/";

export function prepareSpec(document: Document): Document {
  const prepared = structuredClone(document);
  const components = prepared.components.schemas;

  // The generator drops boolean schemas, so the unversioned indexes (widened to accept extra fields) would accept a
  // malformed version 2 document. Their zod branches allow only an absent (or null) `schemaVersion`; the committed spec
  // keeps `false`.
  for (const name of ["RegionMap", "LegacyRegionMap"]) {
    const unversioned = components[name];
    if (typeof unversioned === "object" && unversioned.properties) {
      unversioned.properties.schemaVersion = { type: "null" };
    }
  }

  function responseSchema(schema: Schema, preserveMapFields = false): Schema {
    return mapSchema(schema, (object) => {
      if (object.$ref?.startsWith(componentPrefix)) {
        const name = object.$ref.slice(componentPrefix.length);
        const responseName = `GrowResponse_${name}`;
        if (!(responseName in components)) {
          if (!(name in components)) throw new Error(`Missing schema ${name}`);
          components[responseName] = true;
          components[responseName] = responseSchema(components[name], name === "RegionMap");
        }
        object.$ref = componentPrefix + responseName;
      }

      // The current and archived index formats overlap. Either union branch must preserve the stored map.
      if (preserveMapFields && object.properties && object.additionalProperties === false) {
        object.additionalProperties = true;
      }

      if ((object.type === undefined || object.type === "string") &&
          object.enum?.length &&
          object.enum.every((value) => typeof value === "string")) {
        object.type = "string";
        delete object.enum;
      }
    });
  }

  for (const [name, schema] of Object.entries(components)) {
    components[name] = mapSchema(schema);
  }
  for (const path of Object.values(prepared.paths)) {
    for (const operation of Object.values(path)) {
      for (const response of Object.values(operation?.responses ?? {})) {
        for (const media of Object.values(response.content ?? {})) {
          if (media.schema !== undefined) media.schema = responseSchema(media.schema);
        }
      }
    }
  }
  return prepared;
}

function mapSchema(schema: Schema, visit: (object: SchemaObject) => void = () => {}): Schema {
  if (typeof schema === "boolean") return schema;
  const mapped = { ...schema };
  // Hey API drops null when converting a mixed string/null enum into a Zod enum.
  if (mapped.enum?.includes(null) && mapped.enum.some((value) => typeof value === "string") &&
      mapped.enum.every((value) => value === null || typeof value === "string")) {
    const literals = mapped.enum.filter((value) => value !== null);
    delete mapped.enum;
    mapped.allOf = [...(mapped.allOf ?? []), { anyOf: [{ type: "string", enum: literals }, { type: "null" }] }];
  }
  visit(mapped);
  if (mapped.properties) {
    mapped.properties = Object.fromEntries(
      Object.entries(mapped.properties).map(([name, value]) => [name, mapSchema(value, visit)]),
    );
  }
  for (const key of ["items", "additionalProperties", "if", "then", "else"] as const) {
    const child = mapped[key];
    if (child !== undefined) mapped[key] = mapSchema(child, visit);
  }
  for (const key of ["prefixItems", "allOf", "anyOf", "oneOf"] as const) {
    mapped[key] = mapped[key]?.map((child) => mapSchema(child, visit));
  }

  // Hey API treats items: true as another tuple element even when maxItems caps the tuple.
  if (mapped.prefixItems && mapped.maxItems === mapped.prefixItems.length && mapped.items === true) {
    delete mapped.items;
  }
  return mapped;
}

export function normalizeEmptyResponses(model: IR.Model): void {
  // Hey API models only a bodyless 204 as void. An unknown branch swallows other success responses.
  for (const path of Object.values(model.paths ?? {})) {
    for (const operation of Object.values<IR.OperationObject>(path)) {
      for (const [status, response] of Object.entries(operation.responses ?? {})) {
        if (response && status.startsWith("2") && !response.mediaType && response.schema.type === "unknown") {
          response.schema.type = "void";
        }
      }
    }
  }
}
