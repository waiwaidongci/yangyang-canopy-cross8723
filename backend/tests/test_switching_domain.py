"""换布边改料清单的领域优化规则。"""

from src.domain.features import SUPPORTED, CrossModel, Support
from src.domain.switching import plan_switches

MIN_ROWS, MIN_LOTS = 6, 2


def make_model(estimates, supported):
    """Build a model whose cross estimate equals the given per-pair value."""
    seams = {seam for seam, _ in estimates}
    edges = {edge for _, edge in estimates}
    return CrossModel(
        intercept=0.0,
        seams={seam: 0.0 for seam in seams},
        edges={edge: 0.0 for edge in edges},
        support={pair: Support(10, 3) if pair in supported else Support() for pair in estimates},
        offsets={pair: value for pair, value in estimates.items()},
        min_rows=MIN_ROWS,
        min_lots=MIN_LOTS,
    )


def pending(*rows):
    return [{'id': seam_id, 'lot_id': lot, 'split': 'pending', 'seam_type': seam,
             'edge_finish': edge, 'wrinkle_mm': None}
            for seam_id, lot, seam, edge in rows]


def switched_to(items):
    return {item.id: item.assigned_edge for item in items if item.switched}


ALL = {('s1', 'e0'), ('s1', 'e1'), ('s2', 'e0'), ('s2', 'e1'), ('s3', 'e0'), ('s3', 'e1')}


def test_budget_goes_to_the_highest_peak_not_the_biggest_gain():
    model = make_model({('s1', 'e0'): 10.0, ('s1', 'e1'): 9.0,
                        ('s2', 'e0'): 9.0, ('s2', 'e1'): 0.0,
                        ('s3', 'e0'): 8.0, ('s3', 'e1'): 0.0}, ALL)
    rows = pending(('A', 'L1', 's1', 'e0'), ('B', 'L1', 's2', 'e0'), ('C', 'L2', 's3', 'e0'))
    alts = {'A': ['e1'], 'B': ['e1'], 'C': ['e1']}
    items, summary = plan_switches(model, rows, alts, budget=1, locked={})
    # 只压最高峰：改 A（10→9），而不是收益最大的 B（9→0）。
    assert switched_to(items) == {'A': 'e1'}
    assert summary['最高估计峰高（mm）'] == 9.0
    assert summary['总估计峰高（mm）'] == 9.0 + 9.0 + 8.0


def test_same_peak_picks_lower_total():
    model = make_model({('s1', 'e0'): 10.0, ('s1', 'e1'): 9.0,
                        ('s2', 'e0'): 10.0, ('s2', 'e1'): 8.0,
                        ('s3', 'e0'): 5.0, ('s3', 'e1'): 5.0}, ALL)
    rows = pending(('A', 'L1', 's1', 'e0'), ('B', 'L1', 's2', 'e0'), ('C', 'L2', 's3', 'e0'))
    alts = {'A': ['e1'], 'B': ['e1'], 'C': ['e1']}
    items, summary = plan_switches(model, rows, alts, budget=1, locked={})
    # 两种改法最高都是 10，改 B 的总峰高更低（10+8+5 < 9+10+5）。
    assert switched_to(items) == {'B': 'e1'}
    assert summary['最高估计峰高（mm）'] == 10.0
    assert summary['总估计峰高（mm）'] == 10.0 + 8.0 + 5.0


def test_switch_needs_both_pairs_supported():
    model = make_model({('s1', 'e0'): 10.0, ('s1', 'e1'): 1.0,
                        ('s2', 'e0'): 10.0, ('s2', 'e1'): 1.0},
                       supported={('s1', 'e1'), ('s2', 'e0')})
    rows = pending(('A', 'L1', 's1', 'e0'), ('B', 'L1', 's2', 'e0'))
    alts = {'A': ['e1'], 'B': ['e1']}
    items, summary = plan_switches(model, rows, alts, budget=2, locked={})
    # A 的原做法未过门槛、B 的备选未过门槛，都不能改。
    assert switched_to(items) == {}
    assert summary['改料缝位数'] == 0
    assert all(item.assigned_edge == 'e0' for item in items)


def test_locked_seams_follow_the_list_and_still_count():
    model = make_model({('s1', 'e0'): 10.0, ('s1', 'e1'): 9.0,
                        ('s2', 'e0'): 10.0, ('s2', 'e1'): 0.0}, ALL - {('s3', 'e0'), ('s3', 'e1')})
    rows = pending(('A', 'L1', 's1', 'e0'), ('B', 'L1', 's2', 'e0'))
    items, summary = plan_switches(model, rows, {'B': ['e1']}, budget=1, locked={'A': 'e1'})
    by_id = {item.id: item for item in items}
    assert by_id['A'].locked and by_id['A'].assigned_edge == 'e1'
    assert by_id['B'].switched and by_id['B'].assigned_edge == 'e1'
    assert summary['最高估计峰高（mm）'] == 9.0  # 已领料的峰高照算
    assert summary['其中已领锁定'] == 1


def test_zero_budget_keeps_everything_and_reports_peak():
    model = make_model({('s1', 'e0'): 7.5, ('s1', 'e1'): 1.0}, {('s1', 'e0'), ('s1', 'e1')})
    rows = pending(('A', 'L1', 's1', 'e0'))
    items, summary = plan_switches(model, rows, {'A': ['e1']}, budget=0, locked={})
    assert switched_to(items) == {}
    assert summary['最高估计峰高（mm）'] == 7.5
    assert items[0].status == SUPPORTED
