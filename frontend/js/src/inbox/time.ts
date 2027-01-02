const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export function shortTime(iso: string, now = new Date()): string {
  const age = now.getTime() - new Date(iso).getTime();
  if (age < MINUTE) return "now";
  if (age < HOUR) return `${Math.floor(age / MINUTE)}m`;
  if (age < DAY) return `${Math.floor(age / HOUR)}h`;
  if (age < 7 * DAY) return `${Math.floor(age / DAY)}d`;
  return new Date(iso).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

export function byDay<T>(
  items: T[],
  createdAt: (item: T) => string,
  now = new Date()
): { title: string; items: T[] }[] {
  const isToday = (item: T) =>
    new Date(createdAt(item)).toDateString() === now.toDateString();
  return [
    { title: "Today", items: items.filter(isToday) },
    { title: "Previously", items: items.filter((item) => !isToday(item)) },
  ].filter((section) => section.items.length > 0);
}
