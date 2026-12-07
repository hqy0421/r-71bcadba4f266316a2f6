"""Build and validate closed cut contours and physical notch strokes."""

from dataclasses import dataclass
import math

from seamgrade.grading import GradedPiece, GradedOpening, add, cross, dot, scale, sub
from seamgrade.model import Point

EPSILON = 1e-7


class CutError(ValueError):
    """A graded piece cannot be cut with the requested geometry."""


class OpeningError(CutError):
    """A closed inner ring cannot be cut; carries a preview focus for the desk."""

    def __init__(self, message, opening_id=None, name=None, focus=None):
        super().__init__(message)
        self.opening_id = opening_id
        self.name = name
        self.focus = focus


@dataclass(frozen=True)
class CutNotch:
    name: str
    edge: str
    stitch_point: Point
    tip: Point
    rim: Point


@dataclass(frozen=True)
class CutOpening:
    opening_id: str
    name: str
    seam: tuple[Point, ...]
    contour: tuple[Point, ...]
    notches: tuple[CutNotch, ...]


@dataclass(frozen=True)
class CutPiece:
    graded: GradedPiece
    seam: tuple[Point, ...]
    contour: tuple[Point, ...]
    notches: tuple[CutNotch, ...]
    openings: tuple[CutOpening, ...] = ()


def segments(ring):
    return tuple(zip(ring, ring[1:] + ring[:1]))


def signed_area(ring):
    origin = ring[0]
    return sum(cross(sub(a, origin), sub(b, origin)) for a, b in segments(ring)) / 2


def unit(vector):
    length = math.hypot(*vector)
    if length < EPSILON:
        raise CutError("Collapsed segment")
    return scale(vector, 1 / length)


def outward(vector, sign):
    x, y = vector
    return sign * y, -sign * x


def covers(a, b, p):
    return (min(a[0], b[0]) - EPSILON <= p[0] <= max(a[0], b[0]) + EPSILON
            and min(a[1], b[1]) - EPSILON <= p[1] <= max(a[1], b[1]) + EPSILON)


def intersects(a, b, c, d):
    ab, cd = sub(b, a), sub(d, c)
    turns = [cross(ab, sub(p, a)) for p in (c, d)]
    back = [cross(cd, sub(p, c)) for p in (a, b)]
    for turn, p in zip(turns, (c, d)):
        if abs(turn) <= EPSILON and covers(a, b, p):
            return True
    for turn, p in zip(back, (a, b)):
        if abs(turn) <= EPSILON and covers(c, d, p):
            return True
    return (turns[0] * turns[1] < 0 and back[0] * back[1] < 0
            and all(abs(value) > EPSILON for value in turns + back))


def check_ring(ring):
    if len(ring) < 3 or abs(signed_area(ring)) <= EPSILON:
        raise CutError("Closed outline has no area")
    pairs = segments(ring)
    for i, (a, b) in enumerate(pairs):
        if math.dist(a, b) <= EPSILON:
            raise CutError("Outline contains a collapsed segment")
        prev = sub(a, ring[i - 1])
        curr = sub(b, a)
        if abs(cross(prev, curr)) <= EPSILON and dot(prev, curr) < 0:
            raise CutError("Outline doubles back on itself")
        for j in range(i + 2, len(pairs) - (i == 0)):
            if intersects(a, b, *pairs[j]):
                raise CutError("Outline crosses itself")


def inside(point, ring):
    x, y = point
    crossings = 0
    for (ax, ay), (bx, by) in segments(ring):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            crossings += 1
    return crossings % 2 == 1


def offset_ring(ring, width, sign, inner=False):
    if width == 0:
        return ring
    normals = [outward(unit(sub(b, a)), sign) for a, b in segments(ring)]
    result = []
    for index, corner in enumerate(ring):
        before, after = normals[index - 1], normals[index]
        bisector = add(before, after)
        denominator = 1 + dot(before, after)
        if denominator < 0.02:
            raise CutError("Corner is too sharp for the current allowance")
        result.append(add(corner, scale(bisector, width / denominator)))
    contour = tuple(result)
    check_ring(contour)
    if inner:
        # An inner ring offsets toward the hole, so its contour must sit inside it.
        if not inside(contour[0], ring) or any(intersects(a, b, c, d)
                                               for a, b in segments(ring)
                                               for c, d in segments(contour)):
            raise CutError("Inner seam allowance collapses into the hole cut line")
    elif (signed_area(contour) * sign <= 0 or not inside(ring[0], contour)
            or any(intersects(a, b, c, d) for a, b in segments(ring)
                   for c, d in segments(contour))):
        raise CutError("Allowance contour does not enclose the sewing outline")
    return contour


def point_segment_distance(point, a, b):
    edge = sub(b, a)
    run = dot(edge, edge)
    if run <= EPSILON:
        return math.dist(point, a)
    fraction = min(1.0, max(0.0, dot(sub(point, a), edge) / run))
    return math.dist(point, add(a, scale(edge, fraction)))


def ring_gap(inner, outer):
    """Smallest clearance between two closed rings; zero means they touch or cross."""
    pairs = [(a, b) for a, b in segments(inner)]
    return min(point_segment_distance(point, a, b)
               for point in inner for a, b in segments(outer))


def centroid(ring):
    return (sum(point[0] for point in ring) / len(ring),
            sum(point[1] for point in ring) / len(ring))


def rings_cross(inner, outer):
    if any(intersects(a, b, c, d) for a, b in segments(inner) for c, d in segments(outer)):
        return True
    return ring_gap(inner, outer) <= EPSILON


def build_notches(owner, traces, sign, width, contour):
    marks = []
    for notch in owner.notches:
        trace = traces[notch.edge]
        point, tangent = trace.at(trace.length * notch.fraction)
        direction = outward(tangent, sign)
        rim, tip = notch_mark(point, direction, width, contour)
        marks.append(CutNotch(notch.name, notch.edge, point, tip, rim))
    return tuple(marks)


def build_opening(graded: GradedOpening, width: float, outer_seam, outer_contour):
    opening = graded.opening
    seam = None
    try:
        if any(trace.length <= EPSILON for trace in graded.traces.values()):
            raise CutError("The inner ring has collapsed")
        seam = graded.ring()
        check_ring(seam)
        if rings_cross(seam, outer_seam):
            raise CutError("The inner ring meets or crosses the outer outline")
        hole_sign = 1 if signed_area(seam) > 0 else -1
        # The allowance grows toward the hole interior: opposite to the ring's outward side.
        contour = offset_ring(seam, width, -hole_sign, inner=True)
        if rings_cross(contour, outer_contour):
            raise CutError("The inner cut line meets or crosses the outer cut contour")
        notches = build_notches(opening, graded.traces, -hole_sign, width, contour)
        return CutOpening(opening.id, opening.name, seam, contour, notches)
    except CutError as exc:
        if isinstance(exc, OpeningError):
            raise
        raise OpeningError(f"{opening.name}: {exc}", opening.id, opening.name,
                           centroid(seam) if seam else None) from exc


def rim_distance(point, direction, contour):
    distances = []
    for a, b in segments(contour):
        edge = sub(b, a)
        denominator = cross(direction, edge)
        if abs(denominator) < EPSILON:
            continue
        delta = sub(a, point)
        ray = cross(delta, edge) / denominator
        along = cross(delta, direction) / denominator
        if ray > EPSILON and -EPSILON <= along <= 1 + EPSILON:
            distances.append(ray)
    if not distances:
        raise CutError("A notch cannot reach the cut contour")
    return min(distances)


def notch_mark(point, direction, width, contour):
    if width:
        distance = rim_distance(point, direction, contour)
        rim = add(point, scale(direction, distance))
        tip = add(rim, scale(direction, -min(3, distance / 2)))
    else:
        rim = point
        tip = sub(point, scale(direction, 3))
    return rim, tip


def build(graded: GradedPiece) -> CutPiece:
    if any(trace.length <= EPSILON for trace in graded.traces.values()):
        raise CutError("A sewing edge has collapsed")
    seam = graded.ring()
    check_ring(seam)
    sign = 1 if signed_area(seam) > 0 else -1
    width = graded.piece.allowance
    contour = offset_ring(seam, width, sign)

    marks = []
    for notch in graded.piece.notches:
        trace = graded.traces[notch.edge]
        point, tangent = trace.at(trace.length * notch.fraction)
        direction = outward(tangent, sign)
        rim, tip = notch_mark(point, direction, width, contour)
        marks.append(CutNotch(notch.name, notch.edge, point, tip, rim))

    openings = tuple(build_opening(item, width, seam, contour)
                     for item in graded.openings)
    return CutPiece(graded, seam, contour, tuple(marks), openings)
