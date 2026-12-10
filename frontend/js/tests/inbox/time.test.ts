import { byDay, shortTime } from "../../src/inbox/time";

const NOW = new Date(2026, 11, 9, 15, 0, 0);
const ago = (ms: number) => new Date(NOW.getTime() - ms).toISOString();
const MINUTE = 60_000;

describe("shortTime", () => {
  it.each([
    [0, "now"],
    [59 * 1000, "now"],
    [-5 * MINUTE, "now"], // a clock slightly ahead of the server's
    [3 * MINUTE, "3m"],
    [59 * MINUTE, "59m"],
    [60 * MINUTE, "1h"],
    [23 * 60 * MINUTE, "23h"],
    [24 * 60 * MINUTE, "1d"],
    [6 * 24 * 60 * MINUTE, "6d"],
  ])("%i ms ago is %s", (age, expected) => {
    expect(shortTime(ago(age), NOW)).toBe(expected);
  });

  it("shows a date from a week on", () => {
    expect(shortTime(ago(8 * 24 * 60 * MINUTE), NOW)).toBe(
      new Date(2026, 11, 1).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      })
    );
  });
});

describe("byDay", () => {
  const createdAt = (item: { at: string }) => item.at;

  it("splits by the viewer's local date and keeps the order", () => {
    const today = [
      { at: new Date(2026, 11, 9, 14).toISOString() },
      { at: new Date(2026, 11, 9, 0, 5).toISOString() },
    ];
    const before = [{ at: new Date(2026, 11, 8, 23, 59).toISOString() }];

    expect(byDay([...today, ...before], createdAt, NOW)).toEqual([
      { title: "Today", items: today },
      { title: "Previously", items: before },
    ]);
  });

  it("leaves out empty sections", () => {
    const before = [{ at: new Date(2026, 10, 1).toISOString() }];
    expect(byDay(before, createdAt, NOW)).toEqual([
      { title: "Previously", items: before },
    ]);
    expect(byDay([], createdAt, NOW)).toEqual([]);
  });
});
