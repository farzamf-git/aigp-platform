// The deploy view's model: generic service groups in dependency-depth order, folding and "not started (needs X)".
import { describe, expect, it } from "vitest";
import type * as Wire from "./contracts.generated";
import { consoleHost, deployColumns, logGroupUrl, serviceOf } from "./DeployTiles";

const at = (s: number) => new Date(Date.UTC(2026, 11, 28, 14, 0, s)).toISOString();
const base = { use_case_ref: "use-case:orders", stack_name: "uc-orders", change_set_name: "c", change_set_status: "CREATE_COMPLETE", change_set_reason: null,
  execution_status: "EXECUTE_IN_PROGRESS", parameters: [], route_pending: false, route_ref: null, route_status: null, stack_reason: null, progress: null,
  region: "ap-southeast-1", settings_function: null, worker_function: null, custom_functions: [], observed_at: at(0) } satisfies Partial<Wire.StackDeployState>;
const roles = ["R1", "R2", "R3", "R4"].map(id => `Add ${id} AWS::IAM::Role`);
const data: Wire.StackDeployState = { ...base, stack_status: "CREATE_FAILED",
  changes: ["Add Key AWS::KMS::Key", ...roles, "Add Table AWS::DynamoDB::Table", "Add Db AWS::RDS::DBInstance", "Add Seed Custom::Seed"],
  edges: ["Table Key", "Db Key", "Db Table", "Seed Db", "R1 Key"] };
const events: Wire.StackEvent[] = [
  { logical_id: "Db", status: "CREATE_FAILED", reason: "DBInstanceClass not supported", at: at(50) },
  { logical_id: "Db", status: "CREATE_IN_PROGRESS", reason: null, at: at(30) },
  { logical_id: "Table", status: "CREATE_COMPLETE", reason: null, at: at(25) },
  { logical_id: "Table", status: "CREATE_IN_PROGRESS", reason: null, at: at(12) },
  { logical_id: "Key", status: "CREATE_COMPLETE", reason: null, at: at(10) },
  { logical_id: "Key", status: "CREATE_IN_PROGRESS", reason: null, at: at(1) },
  { logical_id: "uc-orders", status: "CREATE_IN_PROGRESS", reason: null, at: at(0) },
  { logical_id: "Key", status: "DELETE_COMPLETE", reason: null, at: at(-100) },  // an earlier operation: ignored
];

describe("deployColumns", () => {
  const view = deployColumns({ data, progress: null, seen: new Set(), stackDone: false, events });
  it("groups by service namespace in depth order, with no knowledge base column", () => {
    expect(view.columns.map(column => column.name)).toEqual(["Security", "DynamoDB", "RDS", "Custom"]);
    expect(serviceOf("Custom::Seed")).toBe("Custom");
  });
  it("folds more than three of one type and takes statuses from this operation's events", () => {
    expect(view.columns[0].tiles.map(tile => tile.name)).toEqual(["Encryption key", "IAM roles (4)"]);
    const byId = new Map(view.tiles.map(tile => [tile.id, tile]));
    expect(byId.get("Key")?.state).toBe("done");
    expect(byId.get("Db")?.state).toBe("failed");
    expect(byId.get("Db")?.reason).toBe("DBInstanceClass not supported");
    expect(byId.get("Seed")?.detail).toBe("not started (needs Database)");
    expect(byId.get("Table")?.neededBy).toEqual(["Db"]);
    expect(view.done).toBe(2);
  });
  it("builds the CloudWatch Logs link with the double-encoded log group", () => {
    expect(logGroupUrl("ap-southeast-1", "/aws/lambda/x", 1, 2)).toBe(
      "https://ap-southeast-1.console.aws.amazon.com/cloudwatch/home?region=ap-southeast-1#logsV2:log-groups/log-group/$252Faws$252Flambda$252Fx/log-events$3Fstart$3D1$26end$3D2");
    expect(logGroupUrl(null, "/x")).toBeNull();
  });
  it("links a Custom resource to its ServiceToken Lambda's logs", () => {
    const seeded = deployColumns({ data: { ...data, custom_functions: ["Seed uc-orders-SeedFn"] }, progress: null, seen: new Set(), stackDone: false, events });
    expect(seeded.tiles.find(tile => tile.id === "Seed")?.links?.map(link => link.label)).toEqual(["Open in AWS", "Lambda logs"]);
    expect(view.tiles.find(tile => tile.id === "Seed")?.links?.map(link => link.label)).toEqual(["Open in AWS"]);
  });
  it("builds the console host from the Region's partition", () => {
    expect(consoleHost("ap-southeast-1")).toBe("ap-southeast-1.console.aws.amazon.com");
    expect(consoleHost("cn-north-1")).toBe("console.amazonaws.cn");
    expect(consoleHost("us-gov-west-1")).toBe("console.amazonaws-us-gov.com");
  });
});
