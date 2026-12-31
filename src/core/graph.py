"""Validate named ports and topologically order module instances."""
from graphlib import TopologicalSorter
from common.protocol import check


def compile_ports(selection, graph, registry, schemas, inputs, sinks, required=()):
    check(set(graph)=={"connections","outputs"}, "Graph fields")
    edges, outputs = graph["connections"], graph["outputs"]
    sources = dict(inputs)
    targets, specs = {}, {}
    for node,name in sorted(selection.items()):
        check(node.isidentifier() and node!="input" and name in registry,"Invalid node or module")
        spec = specs[node] = registry[name]
        for side,ports in (("inputs",targets),("outputs",sources)):
            for port,schema in spec.metadata[side].items():
                check(port.isidentifier() and schema in schemas,"Unknown port schema")
                ports[node+"."+port] = schema
    check(edges.keys()==targets.keys(),"Missing or unexpected input")
    check(set(outputs)<=sinks.keys() and set(required)<=outputs.keys(),"Graph sinks")
    deps = {node:set() for node in specs}
    for dest,src in edges.items():
        check(sources.get(src)==targets[dest],"Wrong ports for "+dest)
        parent = src.split(".")[0]
        if parent!="input":
            deps[dest.split(".")[0]].add(parent)
    for name,src in outputs.items():
        check(sources.get(src)==sinks[name],"Wrong graph output")
    return {node:specs[node] for node in TopologicalSorter(deps).static_order()}
