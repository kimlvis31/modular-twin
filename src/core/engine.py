"""Scenario-neutral graph compilation and synchronous, integer-time execution."""

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
import heapq
import re
from types import MappingProxyType

from core.registry import discover
from common.protocol import boundary, check, digest, encode

PHASES = ("decide", "advance", "observe")


@dataclass(frozen=True)
class Signature:
    phase: str
    inputs: dict
    outputs: dict
    executor: str = "inline"


def compile_graph(cfg, services, schemas, private):
    check(cfg["format"] == "mt.scenario.v1", "Scenario version")
    clock, nodes = cfg["clock"], cfg["nodes"]
    h, n, count = (clock[k] for k in ("physics_hz", "ticks_per_window", "windows"))
    check(all(type(x) is int and x > 0 for x in (h, n, count))
          and h <= 10**9 and boundary(n * count, h) < 2**63, "Clock")
    modules = discover()
    specs, deps, loads = {}, {}, {}
    for name, node in nodes.items():
        check(re.fullmatch("[a-z][a-z0-9_]*", name), "Node ID")
        check(("service" in node) ^ ("module" in node), "One provider per node")
        if "module" in node:
            loads[name] = spec = modules[node["module"]]
            sig = Signature("decide", spec.metadata["inputs"], spec.metadata["outputs"])
        else:
            sig = services[node["service"]]
            check(node["outputs"] == sig.outputs, f"Service outputs: {name}")
        specs[name] = sig
        mode = cfg["executors"][node["executor"]]["mode"]
        check((mode == "inline" if sig.executor == "inline" else mode in ("local", "remote"))
              and node["phase"] == sig.phase, f"Placement: {name}")
        check(set(node["inputs"]) == set(sig.inputs), f"Input ports: {name}")
        for port, schema in {**sig.inputs, **sig.outputs}.items():
            check(re.fullmatch("[a-z][a-z0-9_]*", port) and schema in schemas, f"Unknown port: {port}")
        check(sig.phase != "decide" or not private.intersection(sig.inputs.values()), "Private inputs")
        deps[name] = set()

    for name, node in nodes.items():
        for port, edge in node["inputs"].items():
            producer, output = edge["from"].split(".")
            schema = specs[producer].outputs[output]
            mode = edge["delivery"]
            check(specs[producer].phase != "observe", "Evaluation is a sink")
            check(schema == specs[name].inputs[port] == edge.get("schema", schema), "Schema mismatch")
            check(mode in ("now", "inbox", "latest"), "Delivery")
            check(mode == schemas[schema][0], "Delivery shape")
            if mode == "latest":
                schemas[schema][1](cfg["initial"][edge["from"]])
            if mode == "now":
                check(PHASES.index(specs[producer].phase) <= PHASES.index(node["phase"]), "Backward edge")
                deps[name].add(producer)
    order = []
    for phase in PHASES:
        pending = {name for name in nodes if specs[name].phase == phase}
        while pending:
            ready = sorted(name for name in pending if deps[name].issubset(order))
            check(ready, "Zero-delay cycle")
            order.append(ready[0])
            pending.remove(ready[0])
    check(len(order) == len(nodes) > 0, "Missing execution phase")
    return order, specs, loads


def run(cfg, plan, schemas, services, run_id, emit):
    """One run per set of instances. On any failure discard the entire session."""
    order, specs, loads = plan
    h, n, count = (cfg["clock"][k] for k in ("physics_hz", "ticks_per_window", "windows"))
    nodes, instances = cfg["nodes"], {}
    queues, latest = {}, {}
    for name in order:
        for port, edge in nodes[name]["inputs"].items():
            if edge["delivery"] != "now":
                queues[name, port] = []
                if edge["delivery"] == "latest":
                    latest[name, port] = cfg["initial"][edge["from"]]
    with ExitStack() as stack:
        for name in order:
            obj = loads[name].load() if name in loads else services[name]
            instances[name] = obj
            if hasattr(obj, "close"):
                stack.callback(obj.close)
            if hasattr(obj, "start"):
                seed = int(digest([cfg["seed"], name])[:8], 16)
                obj.start(deepcopy(nodes[name].get("config", {})), seed)

        for k in range(count):
            a, b = boundary(k*n, h), boundary((k+1)*n, h)
            values, deliveries = {}, {}
            for name in order:
                obj = instances[name]
                ctx = dict(run_id=run_id, instance_id=name, step_id=k, t0_ns=a, t1_ns=b)
                inputs = {}
                for port, edge in nodes[name]["inputs"].items():
                    key = name, port
                    if edge["delivery"] == "now":
                        inputs[port] = values[edge["from"]]
                        continue
                    due = []
                    while queues[key] and queues[key][0][0] <= a:
                        due.append(heapq.heappop(queues[key])[-1])
                    if key in latest and due:
                        latest[key] = due[-1]
                    inputs[port] = latest.get(key, due)
                    deliveries[f"{name}.{port}"] = inputs[port]
                if hasattr(obj, "on_boundary"):
                    obj.on_boundary(MappingProxyType(ctx))
                out = obj.step(MappingProxyType(deepcopy(inputs)))
                check(isinstance(out, dict) and set(out) == set(specs[name].outputs), f"Outputs: {name}")
                encode(out)
                for port, value in out.items():
                    schema = specs[name].outputs[port]
                    schemas[schema][1](value)
                    values[f"{name}.{port}"] = deepcopy(value)
            for name in order:
                if name not in loads and hasattr(instances[name], "commit"):
                    instances[name].commit()
            for key, q in queues.items():
                name, port = key
                src = nodes[name]["inputs"][port]["from"]
                items = values[src]
                if key in latest:
                    items = [items]
                for seq, item in enumerate(items):
                    when = item["as_of_ns"] if key in latest else item["available_ns"]
                    heapq.heappush(q, (when, src, k, seq, item))
            emit(dict(run_id=run_id, step_id=k, t0_ns=a, t1_ns=b,
                      delivered=deliveries, outputs=values))
        return {f"{name}.{port}": len(q) for (name, port), q in queues.items()}
