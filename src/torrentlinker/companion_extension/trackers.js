// The Trackers the companion can pair (ADR-0025). c411 is the only one.
export const TRACKERS = {
  c411: { id: "c411", name: "c411", origin: "https://c411.org" },
};
export const tabPattern = (tracker) => TRACKERS[tracker].origin + "/*";
export const ownsUrl = (tracker, url) =>
  typeof url === "string" && url.startsWith(TRACKERS[tracker].origin + "/");
