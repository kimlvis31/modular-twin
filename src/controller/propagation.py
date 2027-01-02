"""Schedule only isolated, fully authorized radio reservations."""
from common.protocol import check
from network.packets import drive


def execute(plans,build,measure,now,end):
    groups = []
    used = set()
    last = now
    for plan in plans:
        check(last<=plan["begin"]<plan["end"]<=end,"Overlapping reservations must share one radio queue")
        last = plan["end"]
        names = set(plan["devices"])
        if not groups or used.intersection(names):
            groups.append([])
            used.clear()
        groups[-1].append(plan)
        used.update(names)
    timeline = getattr(measure,"temporal",None)
    rows = []
    for group in groups:
        streams = [build(p).run() for p in group]
        if timeline:
            rows.extend(timeline.run(streams))
        else:
            for stream in streams:
                rows.extend(drive([stream],measure))
    return rows
