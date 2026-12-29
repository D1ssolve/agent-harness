"""Original, dependency-free tasks for comparing engineering configurations."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    task: str
    buggy: str
    reference: str
    visible: str
    held_out: str


CASES = (
    Case("clamp-bounds", "Implement clamp(value, low, high) for ordered inclusive integer bounds.",
         "def clamp(value, low, high):\n    return min(value, high)",
         "def clamp(value, low, high):\n    return max(low, min(value, high))",
         "self.assertEqual(clamp(4, 0, 5), 4)",
         "self.assertEqual(clamp(-8, -4, -2), -4)\nself.assertEqual(clamp(8, 0, 5), 5)"),
    Case("stable-dedup", "Remove duplicates from a sequence of strings, keeping first occurrence order.",
         "def dedup(items):\n    return sorted(set(items))",
         "def dedup(items):\n    return list(dict.fromkeys(items))",
         "self.assertEqual(dedup(['a', 'a', 'b']), ['a', 'b'])",
         "self.assertEqual(dedup(['c', 'a', 'c', 'b', 'a']), ['c', 'a', 'b'])"),
    Case("zero-is-value", "Use the fallback only when value is None; preserve legitimate falsy values.",
         "def default(value, fallback):\n    return value or fallback",
         "def default(value, fallback):\n    return fallback if value is None else value",
         "self.assertEqual(default(None, 'fallback'), 'fallback')",
         "self.assertEqual(default(0, 1), 0)\nself.assertIs(default(False, True), False)\nself.assertEqual(default('', 'x'), '')"),
    Case("page-count", "Return how many pages are needed for count >= 0 and size > 0, without float arithmetic.",
         "def page_count(count, size):\n    return count // size",
         "def page_count(count, size):\n    return (count + size - 1) // size",
         "self.assertEqual(page_count(8, 4), 2)",
         "self.assertEqual(page_count(9, 4), 3)\nself.assertEqual(page_count(0, 4), 0)\nself.assertEqual(page_count(10**30 + 1, 10), 10**29 + 1)"),
    Case("half-open-overlap", "Return whether ordered half-open integer ranges [a,b) and [c,d) share any values; equal endpoints within a range make it empty.",
         "def overlaps(a, b, c, d):\n    return max(a, c) <= min(b, d)",
         "def overlaps(a, b, c, d):\n    return max(a, c) < min(b, d)",
         "self.assertTrue(overlaps(1, 5, 2, 3))",
         "self.assertFalse(overlaps(1, 5, 5, 8))\nself.assertFalse(overlaps(1, 5, 2, 2))"),
    Case("stop-on-success", "Call operation up to attempts times, stopping immediately at the first True return. Return False if none succeeds.",
         "def retry(operation, attempts):\n    return any([operation() for _ in range(attempts)])",
         "def retry(operation, attempts):\n    return any(operation() for _ in range(attempts))",
         "self.assertFalse(retry(lambda: False, 2))",
         "calls = []\ndef operation():\n    calls.append(1)\n    return len(calls) == 2\nself.assertTrue(retry(operation, 5))\nself.assertEqual(len(calls), 2)"),
    Case("idempotent-count", "Count distinct event IDs by event type. Ignore later events with the same ID, even if their type differs.",
         "def counts(events):\n    result = {}\n    for event_id, kind in events:\n        result[kind] = result.get(kind, 0) + 1\n    return result",
         "def counts(events):\n    result, seen = {}, set()\n    for event_id, kind in events:\n        if event_id in seen:\n            continue\n        seen.add(event_id)\n        result[kind] = result.get(kind, 0) + 1\n    return result",
         "self.assertEqual(counts([('1', 'paid'), ('2', 'paid')]), {'paid': 2})",
         "self.assertEqual(counts([('1', 'paid'), ('1', 'refunded'), ('2', 'paid')]), {'paid': 2})"),
    Case("exact-suffix", "Strip one exact non-empty suffix from the end of text; otherwise return text unchanged.",
         "def strip_suffix(text, suffix):\n    return text.rstrip(suffix)",
         "def strip_suffix(text, suffix):\n    return text.removesuffix(suffix)",
         "self.assertEqual(strip_suffix('notes.txt', '.txt'), 'notes')",
         "self.assertEqual(strip_suffix('report.t', '.txt'), 'report.t')\nself.assertEqual(strip_suffix('x.txt.txt', '.txt'), 'x.txt')"),
    Case("fresh-default", "Append value and return the list. If no list is supplied, create a fresh list on every call.",
         "def add(value, target=[]):\n    target.append(value)\n    return target",
         "def add(value, target=None):\n    if target is None:\n        target = []\n    target.append(value)\n    return target",
         "target = []\nself.assertIs(add(4, target), target)\nself.assertEqual(target, [4])",
         "first = add(1)\nsecond = add(2)\nself.assertEqual((first, second), ([1], [2]))"),
    Case("ordered-ties", "Sort (name, priority) pairs by decreasing priority; preserve original input order on ties.",
         "def rank(items):\n    return sorted(items, key=lambda x: (-x[1], x[0]))",
         "def rank(items):\n    return sorted(items, key=lambda x: -x[1])",
         "self.assertEqual(rank([('b', 1), ('a', 3)]), [('a', 3), ('b', 1)])",
         "self.assertEqual(rank([('z', 2), ('a', 2), ('b', 3)]), [('b', 3), ('z', 2), ('a', 2)])"),
    Case("valid-zero-ttl", "Keep entries whose integer expires_at is strictly greater than now. A None expiry never expires.",
         "def active(entries, now):\n    return [key for key, expiry in entries if not expiry or expiry > now]",
         "def active(entries, now):\n    return [key for key, expiry in entries if expiry is None or expiry > now]",
         "self.assertEqual(active([('old', 5), ('new', 15)], 10), ['new'])",
         "self.assertEqual(active([('expired', 0), ('none', None), ('equal', 4)], 4), ['none'])"),
    Case("integer-money", "Divide nonnegative integer cents among a positive number of people. Give leftover cents to earliest positions and preserve the total.",
         "def split(cents, people):\n    return [cents // people] * people",
         "def split(cents, people):\n    share, extra = divmod(cents, people)\n    return [share + (i < extra) for i in range(people)]",
         "self.assertEqual(split(12, 3), [4, 4, 4])",
         "self.assertEqual(split(11, 3), [4, 4, 3])\nself.assertEqual(split(2, 4), [1, 1, 0, 0])"),
)
