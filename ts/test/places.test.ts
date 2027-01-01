import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { Answer } from "../src/core/answer.ts";
import { ControlPlane } from "../src/core/control-plane.ts";
import { Places } from "../src/core/places.ts";
import type { Group, Wish } from "../src/core/places.ts";
import { HandClock } from "../src/os/clock.ts";
import { turn } from "./store-help.ts";

interface One {
  readonly sid: string;
}

const refused = (status: number, error: string): Answer => ({ status, body: { error } });
const FULL = refused(429, "acp concurrency limit");
const STOPPING = refused(503, "paihuo is stopping");

/** Places, and what those who want one are told: null for a place, undefined as long as nobody has told them. */
function placesFor(most: number) {
  const [clock, said] = [new HandClock(), [] as string[]];
  const places = new Places<One>({ kind: "acp", most, clock, say: (line) => void said.push(line) });
  const wants = (sid: string, wish: Wish = {}) => {
    const asked = { one: { sid }, answer: undefined as Answer | null | undefined };
    void places.take(asked.one, wish).then((answer) => (asked.answer = answer));
    return asked;
  };
  /** One that stands in line if it has to. */
  const waits = (sid: string, ms = 60_000, group: Group | null = null, pause?: ControlPlane) =>
    wants(sid, {
      group,
      line: pause === undefined ? { ms, joined: () => undefined } : { ms, joined: () => undefined, pause },
    });
  /** Offers the place of an idle session. What `ended` has are the sids in the order in which they had to go. */
  const ended: string[] = [];
  const offers = (one: One, comesBack = false): void => {
    places.offer(one, {
      comesBack,
      end: async () => {
        ended.push(one.sid);
        places.free(one);
      },
    });
  };
  return { places, clock, said, wants, waits, offers, ended };
}

test("so many places, one for each session, and each is free again at once", async () => {
  const { places, wants } = placesFor(2);
  const [a, b, again, c] = [wants("a"), wants("b"), wants("a"), wants("c")];
  assert.deepEqual([places.get("a"), places.get("b"), places.get("c")], [a.one, b.one, undefined]); // Before anybody is told.
  await turn();
  assert.deepEqual([a.answer, b.answer, again.answer, c.answer], [null, null, refused(409, "acp turn in progress"), FULL]);
  places.free(a.one);
  const next = wants("a");
  await turn();
  places.free(a.one); // The late end of an earlier one takes no place away.
  assert.deepEqual([next.answer, places.get("a"), places.all()], [null, next.one, [b.one, next.one]]);
});

describe("the line", () => {
  test("a free place is not taken while dispatch is paused", async () => {
    const control = new ControlPlane();
    control.setPaused(true);
    const { places, wants } = placesFor(2);
    const asked = wants("a", { line: { ms: 60_000, joined: () => undefined, pause: control } });
    await turn();
    assert.deepEqual([asked.answer, places.get("a")], [undefined, undefined]);
    control.setPaused(false);
    await turn();
    assert.deepEqual([asked.answer, places.get("a")], [null, asked.one]);
  });

  test("a pause-gated waiter is not served while paused, even when a place frees", async () => {
    const control = new ControlPlane();
    const { places, wants } = placesFor(1);
    const a = wants("a");
    await turn();
    const asked = { one: { sid: "b" }, answer: undefined as Answer | null | undefined };
    void places
      .take(asked.one, { line: { ms: 60_000, joined: () => undefined, pause: control } })
      .then((answer) => (asked.answer = answer));
    await turn();
    assert.equal(asked.answer, undefined);
    control.setPaused(true);
    places.free(a.one);
    await turn();
    assert.deepEqual([asked.answer, places.get("b")], [undefined, undefined]);
    control.setPaused(false);
    await turn();
    assert.deepEqual([asked.answer, places.get("b")], [null, asked.one]);
  });

  test("a place that gets free goes to the first one, in the same moment", async () => {
    const { places, wants, waits } = placesFor(1);
    const [a, b, c] = [wants("a"), waits("b"), waits("c")];
    await turn();
    assert.deepEqual([a.answer, b.answer, c.answer], [null, undefined, undefined]);
    places.free(a.one);
    assert.equal(places.get("b"), b.one);
    const late = wants("late"); // Nobody can come in between, however quick he is.
    await turn();
    assert.deepEqual([b.answer, c.answer, late.answer], [null, undefined, FULL]);
    places.free(b.one);
    await turn();
    assert.deepEqual([c.answer, places.all()], [null, [c.one]]);
  });

  test("repeated pause does not extend slot-wait budget", async () => {
    const control = new ControlPlane();
    const { clock, wants, waits } = placesFor(1);
    wants("a");
    await turn();
    const asked = waits("b", 1000, null, control);
    await turn();
    control.setPaused(true);
    control.setPaused(true);
    await clock.advance(5000);
    control.setPaused(true);
    await clock.advance(5000);
    control.setPaused(false);
    await clock.advance(999);
    assert.equal(asked.answer, undefined);
    await clock.advance(1);
    await turn();
    assert.deepEqual(asked.answer, FULL);
  });

  test("a timed-out line waiter unregisters pause hooks", async () => {
    const control = new ControlPlane();
    const { clock, wants, waits } = placesFor(1);
    wants("a");
    await turn();
    waits("b", 500, null, control);
    await clock.advance(500);
    await turn();
    control.setPaused(true);
    control.setPaused(true);
    assert.deepEqual(control.listenerCounts(), { pause: 0, unpause: 0 });
  });

  test("whoever has waited long enough is refused, and keeps no place from anybody", async () => {
    const { places, clock, wants, waits } = placesFor(1);
    const [a, b, c] = [wants("a"), waits("b", 1000), waits("c", 5000)];
    await clock.advance(999);
    assert.equal(b.answer, undefined);
    await clock.advance(1);
    await turn();
    assert.deepEqual([b.answer, c.answer], [FULL, undefined]);
    places.free(a.one);
    await turn();
    assert.deepEqual([places.get("b"), c.answer], [undefined, null]);
    await clock.advance(60_000); // Its time in line does not count any more.
    assert.deepEqual([c.answer, places.all()], [null, [c.one]]);
  });

  test("somebody is told as soon as he has a place or stands in line, but not if he is refused", async () => {
    const { places, wants } = placesFor(1);
    const joined: string[] = [];
    const line = (sid: string) => ({ line: { ms: 1000, joined: () => void joined.push(sid) } });
    wants("a", line("a"));
    wants("b", line("b"));
    wants("a", line("again"));
    assert.deepEqual(joined, ["a", "b"]); // Without waiting for anything.
    places.close();
    wants("c", line("c"));
    await turn();
    assert.deepEqual(joined, ["a", "b"]);
  });

  test("at the end nobody gets a place any more, also not from the line", async () => {
    const { places, wants, waits } = placesFor(1);
    const [a, b] = [wants("a"), waits("b")];
    places.close();
    const [c, d] = [waits("c"), wants("a")];
    await turn();
    assert.deepEqual([b.answer, c.answer, d.answer?.status], [STOPPING, STOPPING, 409]);
    places.free(a.one);
    await turn();
    assert.deepEqual(places.all(), []);
  });
});

describe("an idle session", () => {
  test("keeps its place unless it is offered", async () => {
    const { places, wants, waits, offers, ended } = placesFor(1);
    const a = wants("a");
    const b = waits("b");
    await turn();
    assert.equal(b.answer, undefined);
    offers(a.one); // Whoever stands in line gets it at once.
    await turn();
    assert.deepEqual([b.answer, ended, places.all()], [null, ["a"], [b.one]]);
  });

  test("a line waiter is not refused while waiting for an offered session to end", async () => {
    const { places, clock, wants, waits } = placesFor(1);
    const a = wants("a");
    const b = waits("b", 1000);
    await turn();
    let end = (): void => undefined;
    places.offer(a.one, {
      comesBack: true,
      end: () => new Promise((resolve) => (end = resolve)),
    });
    await turn();
    assert.deepEqual([b.answer, places.get("b")], [undefined, b.one]);
    await clock.advance(2000);
    await turn();
    assert.deepEqual([b.answer, places.get("b")], [undefined, b.one]);
    end();
    await turn();
    assert.deepEqual([b.answer, places.all()], [null, [b.one]]);
  });

  test("ends only when somebody needs its place, and that one waits for it", async () => {
    const { places, wants } = placesFor(1);
    const a = wants("a");
    let end = (): void => undefined;
    let isAsked = false;
    places.offer(a.one, {
      comesBack: true,
      end: () => {
        isAsked = true;
        return new Promise((resolve) => (end = resolve));
      },
    });
    await turn();
    assert.equal(isAsked, false);
    const [b, c] = [wants("b"), wants("c")];
    await turn();
    // Its app may be the one that the next one needs, so that one begins only after it. But the place is taken.
    assert.deepEqual([isAsked, b.answer, c.answer, places.get("b")], [true, undefined, FULL, b.one]);
    const again = wants("a"); // Nobody opens its session again before it has ended.
    await turn();
    assert.deepEqual([again.answer?.status, places.get("a")], [409, a.one]);
    places.free(a.one);
    end();
    await turn();
    assert.deepEqual([b.answer, places.all()], [null, [b.one]]);
  });

  test("that is about to end takes no place of the others", async () => {
    const { places, wants } = placesFor(2);
    const [a, other] = [wants("a", { group: { name: "echo", most: 1 } }), wants("other")];
    places.offer(a.one, { comesBack: true, end: () => new Promise(() => undefined) }); // Its agent does not want to end.
    const b = wants("b");
    places.free(other.one);
    const c = wants("c", { group: { name: "echo", most: 1 } });
    await turn();
    assert.deepEqual([places.get("b"), c.answer, places.all()], [b.one, null, [a.one, b.one, c.one]]);
  });

  test("that has work again does not go", async () => {
    const { places, wants, offers, ended } = placesFor(1);
    const a = wants("a");
    offers(a.one);
    assert.equal(places.keep(a.one), true);
    const b = wants("b");
    await turn();
    assert.deepEqual([b.answer, ended], [FULL, []]);
    offers(a.one);
    const c = wants("c");
    assert.equal(places.keep(a.one), false); // Too late: its place is promised.
    offers(a.one);
    await turn();
    assert.deepEqual([c.answer, ended, places.keep(a.one)], [null, ["a"], false]);
  });

  test("goes first if it can come back, and of these the one that is idle for longest", async () => {
    const { wants, waits, offers, ended } = placesFor(4);
    const [a, b, c, d] = [wants("a"), wants("b"), wants("c"), wants("d")];
    offers(b.one);
    offers(d.one, true);
    offers(a.one);
    offers(c.one, true);
    for (const sid of ["1", "2", "3", "4", "5"]) waits(sid);
    await turn();
    assert.deepEqual(ended, ["d", "c", "b", "a"]);
  });

  test("that ends badly does no harm to the one that gets its place", async () => {
    const { places, said, wants } = placesFor(1);
    const a = wants("a");
    places.offer(a.one, { comesBack: false, end: () => Promise.reject(new Error("the disk is full")) });
    const b = wants("b");
    await turn();
    assert.deepEqual([b.answer, said.length, said[0]?.includes("the disk is full")], [null, 1, true]);
    assert.deepEqual(places.all(), [b.one]); // It is gone all the same, and its session can be opened again.
  });
});

describe("a group with a limit of its own", () => {
  const echo = (most: number | null): Group => ({ name: "echo", most });

  test("is full before the others, and does not keep them waiting", async () => {
    const { places, wants, waits } = placesFor(2);
    const a = wants("a", { group: echo(1) });
    const [b, c] = [wants("b", { group: echo(1) }), waits("c", 60_000, echo(1))];
    const d = waits("d"); // It stands behind c, but c cannot take this place.
    await turn();
    assert.deepEqual([a.answer, b.answer, c.answer, d.answer], [null, refused(429, "echo concurrency limit"), undefined, null]);
    places.free(d.one);
    await turn();
    assert.equal(c.answer, undefined);
    places.free(a.one);
    await turn();
    assert.equal(c.answer, null);
  });

  test("does not keep them waiting either when a place gets free later", async () => {
    const { places, wants, waits } = placesFor(2);
    const [, other] = [wants("a", { group: echo(1) }), wants("other")];
    const [b, c] = [waits("b", 60_000, echo(1)), waits("c")];
    places.free(other.one);
    await turn();
    assert.deepEqual([b.answer, c.answer], [undefined, null]); // b stands before c, but its group is full.
  });

  test("makes room among its own, and only if that is enough", async () => {
    const { places, wants, offers, ended } = placesFor(4);
    const [a, b, other] = [wants("a", { group: echo(null) }), wants("b", { group: echo(2) }), wants("other")];
    offers(other.one, true);
    offers(a.one);
    // After a limit became lower, one that makes room would not be enough.
    const low = wants("low", { group: echo(1) });
    await turn();
    assert.deepEqual([low.answer, ended], [refused(429, "echo concurrency limit"), []]);
    const c = wants("c", { group: echo(2) });
    await turn();
    assert.deepEqual([c.answer, ended, places.all()], [null, ["a"], [b.one, other.one, c.one]]);
  });

  test("has no more places than there are for all", async () => {
    const { wants, offers, ended } = placesFor(2);
    const [other] = [wants("other"), wants("a", { group: echo(3) })];
    const b = wants("b", { group: echo(3) });
    await turn();
    assert.deepEqual(b.answer, FULL);
    offers(other.one);
    const c = wants("c", { group: echo(3) });
    await turn();
    assert.deepEqual([c.answer, ended], [null, ["other"]]);
  });
});
