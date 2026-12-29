// Inbox timestamps are Unix seconds. Missing and zero values are not "now".
export function eventTime(seconds: unknown): Date | null {
  return typeof seconds === "number" && seconds > 0 && seconds < 253402300800
    ? new Date(seconds * 1000)
    : null;
}

// Date.parse alone normalizes impossible dates and localizes unzoned strings.
function zonedDate(value: string): Date | null {
  const parts =
    /^(\d{4})-(\d\d)-(\d\d)T([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)$/i.exec(
      value,
    );
  if (!parts) return null;
  const [, year, month, day] = parts;
  const days = new Date(Date.UTC(+year, +month, 0)).getUTCDate();
  if (+month < 1 || +month > 12 || +day < 1 || +day > days) return null;
  return eventTime(Date.parse(value) / 1000);
}

export function receivedTime(value: unknown) {
  return typeof value === "string" ? zonedDate(value.trim()) : eventTime(value);
}

const months = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");

// Mail events carry the Date header independently of their creation time.
export function mailTime(value: unknown): Date | null {
  if (typeof value !== "string") return null;
  const raw = value.trim();
  const header =
    /^(?:[a-z]{3},\s*)?(\d{1,2})\s+([a-z]{3})\s+(\d{4})\s+(\d\d:\d\d(?::\d\d)?)\s+(GMT|UT|UTC|[+-]\d{4})(?:\s+\([^)]*\))?$/i.exec(
      raw,
    );
  if (!header) return zonedDate(raw);
  const [, day, month, year, clock, offset] = header;
  const number = String(months.indexOf(month.toLowerCase()) + 1).padStart(
    2,
    "0",
  );
  const zone = /^[+-]/.test(offset) ? offset : "Z";
  return zonedDate(
    [year, number, day.padStart(2, "0")].join("-") + "T" + clock + zone,
  );
}

export function fullTime(date: Date): string {
  const formatter = new Intl.DateTimeFormat("en-GB", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
    timeZoneName: "longOffset",
  });
  const parts = Object.fromEntries(
    formatter.formatToParts(date).map(({ type, value }) => [type, value]),
  );
  const { year, month, day, hour, minute, second, timeZoneName } = parts;
  return [
    [year, month, day].join("/"),
    [hour, minute, second].join(":"),
    timeZoneName.replace("GMT", "UTC"),
    "·",
    formatter.resolvedOptions().timeZone,
  ].join(" ");
}
