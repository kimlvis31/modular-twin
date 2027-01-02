"""UWB reports accepted at a controller boundary. No poses or channel truth."""
from common.protocol import boundary


class ServerInputs:
    def __init__(self):
        self.pending = {}
        self.latest = {}

    def consume(self, results, now):
        snapshots = {}
        for key, result in results.items():
            rows = snapshots[key] = []
            for obs in result.get("reports",[]):
                self.pending[key,tuple(obs["pair"]),obs["obs_id"]] = obs
            for d in result['decisions']:
                pair = tuple(d['pair'])
                identity = key, pair
                fresh = []
                for obs_id in d.get('received', []):
                    obs = self.pending.pop((key, pair, obs_id), None)
                    if obs and obs['available_ns'] > now:
                        continue
                    if obs:
                        fresh.append(dict(obs, read_ns=now))
                    else:
                        # A sampled legacy recording may contain the receipt ID only.
                        fresh.append(dict(obs_id=obs_id, pair=pair, read_ns=now))
                if fresh:
                    rows.extend(fresh)
                    for report in fresh:
                        last = self.latest.get(identity, {})
                        if report.get('measured_ns', -1) >= last.get('measured_ns', -1):
                            self.latest[identity] = report
                age = d.get('age_ns')
                current = self.latest.get(identity)
                if age is not None and (not current or current.get('measured_ns') != now-age):
                    # The decision still carries the sensor age and range. Do not
                    # reconstruct a completion, arrival or read time from the age.
                    current = dict(pair=pair, measured_ns=now-age, range_m=d.get('range_m'))
                    self.latest[identity] = current
                if current and current not in fresh and age is not None:
                    rows.append(current)
                if not fresh and age is None:
                    rows.append(dict(pair=pair))
            for frame in result.get("consumed",[]):
                data = frame["data"]
                if "pair" in data:
                    rows.append(dict(pair=data["pair"],read_ns=now,available_ns=frame["available_ns"],
                                     serial=frame["payload"],decoded=data,obs_id=frame["serial_id"]))
            for attempt in result.get('attempts', []):
                obs = attempt.get('report')
                if obs:
                    self.pending[key, tuple(obs['pair']), obs['obs_id']] = obs
        return snapshots


def inputs_for(frames, rate):
    index = ServerInputs()
    for frame in frames:
        now = boundary(frame['k'], rate)
        snapshot = frame.get('server_inputs')
        if snapshot is None:
            snapshot = index.consume(frame['results'], now)
        yield now, snapshot
