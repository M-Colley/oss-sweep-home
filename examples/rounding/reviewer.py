"""Independent check for a partial final page with positive integer capacity."""

from pages import pages

if pages(11, 10) == 1:
    print("EXPECTED-FAIL")
    raise SystemExit(1)
for count in range(101):
    for capacity in range(1, 21):
        expected = len(range(0, count, capacity))
        if pages(count, capacity) != expected:
            raise RuntimeError("Boundary check failed")
print("EXPECTED-PASS")
