import http from "k6/http";
import { check, sleep } from "k6";
import { Counter } from "k6/metrics";

const infoRateLimited = new Counter("info_rate_limited_429");
const jobsBackpressured = new Counter("jobs_limited_or_queued");
const unexpected500 = new Counter("unexpected_500_errors");

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    burst_rate_limit: {
      executor: "shared-iterations",
      vus: 6,
      iterations: 24,
      maxDuration: "20s",
    },
  },
  thresholds: {
    unexpected_500_errors: ["count==0"],
    info_rate_limited_429: ["count>0"],
  },
};

const BASE_URL = __ENV.TARGET_URL || "https://127.0.0.1";

export default function () {
  const infoRes = http.post(
    `${BASE_URL}/api/info`,
    JSON.stringify({ url: "file:///etc/passwd" }),
    { headers: { "Content-Type": "application/json" } }
  );

  if (infoRes.status === 429) {
    infoRateLimited.add(1);
  } else if (infoRes.status >= 500) {
    unexpected500.add(1);
  }

  check(infoRes, {
    "info rejected cleanly (400 or 429, never 500)": (r) =>
      r.status === 400 || r.status === 429,
  });

  const jobsRes = http.post(
    `${BASE_URL}/api/jobs`,
    JSON.stringify({
      url: "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4",
      type: "video",
      quality: "480",
      turnstile_token: "XXXX.DUMMY.TOKEN.XXXX",
    }),
    { headers: { "Content-Type": "application/json" } }
  );

  if ([202, 429, 503].includes(jobsRes.status)) {
    jobsBackpressured.add(1);
  } else if (jobsRes.status === 500) {
    unexpected500.add(1);
  }

  check(jobsRes, {
    "jobs accepts 202 or rate-limits 429 / backpressures 503": (r) =>
      r.status === 202 || r.status === 429 || r.status === 503,
  });

  sleep(0.05);
}
