"""弹簧动画与流式卡片网格槽位检测（纯 Python 数学计算，不依赖 Qt）。"""

import math

SPRING_STIFFNESS = 290.0
SPRING_DAMPING = 24.5


def spring_step(pos, vel, target, dt, stiffness=SPRING_STIFFNESS, damping=SPRING_DAMPING):
    """半隐式欧拉法积分单轴二阶弹簧阻尼系统。

    返回 ``(new_pos, new_vel, settled)``；dt 会夹紧到 [0.001, 0.05] 秒，
    避免系统卡顿一帧时数值发散或大跳变。
    """
    dt = max(0.001, min(float(dt), 0.05))
    disp = float(pos) - float(target)
    acc = -float(stiffness) * disp - float(damping) * float(vel)
    new_vel = float(vel) + acc * dt
    new_pos = float(pos) + new_vel * dt
    settled = abs(float(target) - new_pos) < 0.35 and abs(new_vel) < 4.0
    if settled:
        return float(target), 0.0, True
    return new_pos, new_vel, False


def _rect_tuple(rect):
    if isinstance(rect, tuple):
        return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    return (float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()))


def pick_drag_slot(center_x, center_y, slot_rects, current_slot=None, hysteresis=8.0):
    """按拖动卡片的中心点匹配目标 2D 网格槽位索引（支持水平流程与竖直并行列）。

    计算卡片中心到各槽位中心的欧氏距离选出最近候选槽位 ``best_idx``；
    若与 ``current_slot`` 不同，要求中心点沿「当前槽位 → 候选槽位」连线方向
    跨过两槽位垂直平分中线至少 ``hysteresis`` 像素才允许切换，避免停在边界时
    来回抖动（在水平单行或竖直单列上均等价于轴向中线滞回）。
    """
    if not slot_rects:
        return 0
    rects = [_rect_tuple(r) for r in slot_rects]
    if len(rects) == 1:
        return 0

    cx = float(center_x)
    cy = float(center_y)
    centers = [(x + w * 0.5, y + h * 0.5) for x, y, w, h in rects]

    best_idx = min(
        range(len(centers)),
        key=lambda i: (cx - centers[i][0]) ** 2 + (cy - centers[i][1]) ** 2,
    )

    if current_slot is not None and 0 <= current_slot < len(centers) and best_idx != current_slot:
        cur_cx, cur_cy = centers[current_slot]
        cand_cx, cand_cy = centers[best_idx]
        dx = cand_cx - cur_cx
        dy = cand_cy - cur_cy
        dist = math.hypot(dx, dy)
        if dist > 1e-6:
            mid_x = (cur_cx + cand_cx) * 0.5
            mid_y = (cur_cy + cand_cy) * 0.5
            proj = ((cx - mid_x) * dx + (cy - mid_y) * dy) / dist
            if proj < float(hysteresis):
                return current_slot

    return best_idx


def compute_tab_slots(widths, spacing=6.0, left_margin=0.0):
    """按变宽标签顺序计算每个槽位的 ``(x, width)``。"""
    x = float(left_margin)
    gap = float(spacing)
    out = []
    for w in widths or ():
        fw = max(1.0, float(w))
        out.append((x, fw))
        x += fw + gap
    return out


def pick_tab_drop_index(
    drag_center_x,
    widths,
    current_index,
    spacing=6.0,
    left_margin=0.0,
    hysteresis=6.0,
):
    """根据拖动中标签中心点确定目标插入下标（无不等宽震荡）。

    使用被越过邻居槽位的静止中心作为换位阈值：向左需越过左侧邻居中心 - hysteresis，
    向右需越过右侧邻居中心 + hysteresis；换位后该邻居移到对侧，对称间距自动构成滞回死区。
    """
    n = len(widths or ())
    if n <= 1:
        return 0
    cur = max(0, min(int(current_index), n - 1))
    slots = compute_tab_slots(widths, spacing=spacing, left_margin=left_margin)
    cx = float(drag_center_x)
    h = float(hysteresis)

    target = cur
    # 向左检查：找最靠左的且静止中心已被 drag_center_x 越过的邻居
    for i in range(cur):
        nbr_center = slots[i][0] + slots[i][1] * 0.5
        if cx < nbr_center - h:
            target = i
            break
    if target != cur:
        return target

    # 向右检查：找最靠右的且静止中心已被 drag_center_x 越过的邻居
    for i in range(n - 1, cur, -1):
        nbr_center = slots[i][0] + slots[i][1] * 0.5
        if cx > nbr_center + h:
            target = i
            break
    return target
