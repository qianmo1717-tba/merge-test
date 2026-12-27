"""Lightweight observed B/C/D car-following correction for the section proxy."""

from .driver import LENGTH, advance, clip, idm


def chain_delay(view, ego_at, rear_id, rear_delay, step=0.5, window=8.0):
    if ego_at is None and not rear_delay:
        return {}
    order = sorted(view.main, key=lambda c: (-c.s, c.id))
    if not order:
        return {}
    ego = view.ego
    # Infer a local insertion time from the requested arrival time and the visible vehicle only.
    nominal_speed = clip(ego.v, 9.0, 27.0)
    free_time = (view.road.section - ego.s) / nominal_speed
    insertion = clip(3.5 + (ego_at - free_time if ego_at is not None else 0), 1.5, 7.0)
    ego_insert_s = ego.s + nominal_speed * insertion
    index = next((i for i, c in enumerate(order) if c.id == rear_id), None)
    if index is None:
        index = next((i for i, c in enumerate(order)
                      if c.s + c.v * insertion <= ego_insert_s), None)
    if index is None:
        return {}
    affected = order[index:index + 3]
    ahead = order[index - 1] if index else None

    def propagate(uses_insertion):
        states = [(c.s, c.v, c.a) for c in affected]
        for h in range(round(window / step)):
            t = h * step
            previous = states
            states = []
            leader = advance(ahead.s, ahead.v, min(0, ahead.a), min(t, 1.0)) if ahead else None
            if leader and t > 1:
                leader = (leader[0] + leader[1] * (t - 1), leader[1])
            for idx, (s, v, acc) in enumerate(previous):
                front = leader
                if idx == 0 and uses_insertion and ego_at is not None and t >= insertion:
                    merge_position = ego_insert_s + nominal_speed * (t - insertion)
                    if s < merge_position and (front is None or merge_position < front[0]):
                        front = (merge_position, nominal_speed)
                target = idm(v, front[1], front[0] - s - LENGTH) if front else idm(v)
                if idx == 0 and uses_insertion and rear_delay and 1 <= t < 4:
                    target -= min(1.2, rear_delay * v / 6)
                a = clip(clip(target, -3.0, 2.5), acc - 2.5 * step, acc + 2.5 * step)
                ns, nv = advance(s, v, a, step)
                states.append((ns, nv, a))
                leader = (s, v)
        return states

    base, candidate = propagate(False), propagate(True)
    return {car.id: (a[0] - b[0]) / max(8.0, a[1]) for car, a, b in zip(affected, base, candidate)}
