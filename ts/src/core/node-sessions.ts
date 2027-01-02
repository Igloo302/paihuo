/**
 * What this paihuo does with the targets and sessions of other machines: it passes the question and
 * the answer on. All it keeps is which sessions it has started there, and under which run.
 */

import { endForAll, firstOf, sleep, within } from "../os/clock.ts";
import { traceOf } from "../os/errors.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { isId } from "./a2a-words.ts";
import { STOPPING } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { fetchConclusion, recorded } from "./elsewhere.ts";
import type { Fetched } from "./elsewhere.ts";
import { Messages } from "./messages.ts";
import { failed, isRefused, passOn, rowsIn } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import { PACE, askNode, queryOf } from "./node-question.ts";
import type { NodeParts, NodeQuestion, Pace } from "./node-question.ts";
import { NodeWatch, waits } from "./node-waits.ts";
import type { WaitMeans } from "./node-waits.ts";
import { SECOND_HOP } from "./nodes.ts";
import type { Nodes, Route } from "./nodes.ts";
import type { Line } from "./places.ts";
import { nodeProblem } from "./session.ts";
import type { ShowQuestion } from "./show.ts";
import type { Store } from "./store.ts";
import { STOP_MS } from "./turns.ts";

const MAY_RUN = "the task may be running all the same: /sessions shows it";

export interface NodeSessionParts extends NodeParts {
  readonly store: Store;
  readonly nodes: Nodes;
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
  readonly say: (line: string) => void;
  /** Aborted when paihuo ends. */
  readonly ending: AbortSignal;
  /** Other times are for tests. */
  readonly pace?: Pace;
}

/** A task for another machine. */
export interface FarTask {
  /** As it is called here, with the name of the node. */
  readonly target: string;
  /** Only for this paihuo: the node does not hear of it. */
  readonly run: string | null;
  /** All else as it came. The node checks it, for only the node knows its targets and folders. */
  readonly fields: JsonObject;
}

export interface FarList {
  readonly rows: readonly JsonObject[];
  /** For each node "ok", or why it has no rows here. */
  readonly states: ReadonlyMap<string, string>;
}

/** Where a session is, or the answer if nobody can be asked about it. Null if it is on no node. */
export type Place = Route | Answer | null;

export function isRoute(place: Place): place is Route {
  return place !== null && "node" in place;
}

/** The name of a session here. */
function sidOf({ node, name }: Route): string {
  return `${node.name}/${name}`;
}

export class NodeSessions {
  readonly pace: Pace;
  /** Those that go out here. */
  readonly #messages = new Messages();
  readonly #parts: NodeSessionParts;
  readonly #means: WaitMeans;
  /** Aborted as soon as nothing more may begin. */
  readonly #closing = endForAll();
  /** Aborted when nobody waits any more for the answers to what has gone out. */
  readonly #closed = endForAll();
  /** The tasks and messages that have gone out and have no answer yet. */
  readonly #underWay = new Set<Promise<Answer>>();

  constructor(parts: NodeSessionParts) {
    this.#parts = parts;
    this.pace = parts.pace ?? PACE;
    this.#means = { clock: parts.clock, pace: this.pace, ask: (route, question) => this.#ask(route, question) };
    parts.ending.addEventListener("abort", () => this.#closed.abort());
  }

  /** `hop` says that another paihuo asks. */
  async placeOf(sid: string, hop: boolean): Promise<Place> {
    return (await this.placesOf([sid], hop))[0] ?? null;
  }

  /** The answer for a session on a node that is gone, else null. */
  async problem(sid: string): Promise<Answer | null> {
    const place = await this.placeOf(sid, false);
    return isRoute(place) ? null : place;
  }

  /** A session of a node that is gone is not one of ours. */
  async placesOf(sids: readonly string[], hop: boolean): Promise<Place[]> {
    const routes = await this.#parts.nodes.routes(sids);
    return sids.map((sid, n) => {
      const route = routes[n] ?? null;
      return route === null ? nodeProblem(this.#parts.store, sid) : hop ? SECOND_HOP : route;
    });
  }

  /**
   * Starts a task there and remembers its session. It goes out once: if the answer is lost, nobody
   * knows whether it runs. With `line` it waits as long as the node has no place for it.
   */
  start(route: Route, task: FarTask, line: Line | null = null): Promise<Answer> {
    line?.joined(); // They go out in their order. Which one is there first is for the network to say.
    return this.#untilAnswered(this.#start(route, task, line));
  }

  async #start(route: Route, { target, run, fields }: FarTask, line: Line | null): Promise<Answer> {
    const { node, name } = route;
    const told = await this.#taken(route, new Map([...fields, ["target", name]]), line);
    if (told === null) return STOPPING;
    const { status, body } = passOn(node, told);
    const sid = body["sid"] as JsonValue | undefined;
    const answer = { ...body, node: node.name };
    if (status !== 200 || !isId(sid)) return { status, body: answer };
    return { status, body: await recorded(this.#parts, sid, { target, run, node: node.name }, answer) };
  }

  /** Null if paihuo ends before the node has a place. */
  async #taken(route: Route, body: JsonObject, line: Line | null): Promise<Told | null> {
    const { clock } = this.#parts;
    const pause = line?.pause;
    let endsAt = clock.now() + (line?.ms ?? 0);
    while (!this.#closing.signal.aborted) {
      if (pause?.paused) {
        const frozenAt = clock.now();
        await pause.waitWhilePaused(this.#closing.signal);
        if (this.#closing.signal.aborted) return null;
        endsAt += clock.now() - frozenAt;
      }
      if (this.#closing.signal.aborted) return null;
      const told = await this.#tell(route, "/start", body);
      const left = endsAt - clock.now();
      if (told.status !== 429 || left <= 0) return told;
      const delay = Math.min(this.pace.retryMs, left);
      if (delay <= 0) return told;
      if (pause?.paused) continue;
      const halt = endForAll();
      const { signal, drop } = firstOf(this.#closing.signal, halt.signal);
      const off = pause?.onPause(() => halt.abort());
      try {
        await sleep(clock, delay, signal);
      } finally {
        drop();
        off?.();
      }
      if (this.#closing.signal.aborted) return null;
    }
    return null;
  }

  /** What the node says to a POST about a session. Null if that is on no node. */
  post(caller: Caller, path: string, sid: string, fields: JsonObject = new Map()): Promise<Answer | null> {
    return this.#about(caller, sid, (route) => {
      const body = new Map([...fields, ["sid", route.name]]);
      if (path !== "/send") return this.#answer(route, { path, body, limitMs: this.pace.callMs, signal: this.#parts.ending });
      if (this.#closing.signal.aborted) return Promise.resolve(STOPPING);
      return this.#untilAnswered(this.#messages.sent(sidOf(route), () => this.#tell(route, path, body), isRefused).then((told) => passOn(route.node, told)));
    });
  }

  /** Ends the turn of a task of a batch. */
  stop(route: Route, signal: AbortSignal): Promise<Answer> {
    return this.#answer(route, { path: "/stop", body: { sid: route.name }, limitMs: this.pace.callMs, signal });
  }

  show(caller: Caller, sid: string, { limit, offset, extract }: Omit<ShowQuestion, "sid">): Promise<Answer | null> {
    const count = (number: number): number => Math.min(number, Number.MAX_SAFE_INTEGER);
    const page = { limit: limit === null ? null : count(limit), offset: count(offset) || null, extract: extract || null };
    return this.#about(caller, sid, (route) => {
      const path = `/show?${queryOf({ sid: route.name, ...page })}`;
      return this.#whileThere(caller, (signal) => this.#answer(route, { path, limitMs: this.pace.callMs, signal }));
    });
  }

  /** Asks until the turn is over or the time is up. A node that fails may come back until then. */
  wait(caller: Caller, sid: string, seconds: number): Promise<Answer | null> {
    const { clock } = this.#parts;
    const end = clock.now() + seconds * 1000;
    return this.#about(caller, sid, (route) => this.#whileThere(caller, async (signal) => {
      let last: Told | null = null;
      for await (const told of waits(this.#means, route, end - clock.now(), signal)) {
        last = told;
        if (!told.again) break;
      }
      return last === null || (last.again && signal.aborted) ? STOPPING : passOn(route.node, last);
    }));
  }

  /** The rows of several sessions, which change until somebody closes it. One without a route is on a node that is gone. */
  watch(sessions: ReadonlyMap<string, Place>, seconds: number, onAttention = false): NodeWatch {
    // However long the caller has been busy with others, the nodes get a second.
    const routes = new Map([...sessions].map(([sid, place]) => [sid, isRoute(place) ? place : null]));
    return new NodeWatch(this.#means, routes, Math.max(1000, seconds * 1000), endForAll(), (error) => this.#parts.say(traceOf(error)), onAttention);
  }

  /** What comes of every question whether a turn is over, for so many milliseconds. */
  turn(route: Route, ms: number, signal: AbortSignal): AsyncGenerator<Told> {
    return waits(this.#means, route, ms, signal);
  }

  /** The conclusions of turns that are over, for the one who asks. */
  conclusions(caller: Caller, routes: readonly Route[]): Promise<Fetched[]> {
    const until = this.#parts.clock.now() + this.pace.fetchMs; // For all of them together.
    return this.#whileThere(caller, (signal) => Promise.all(routes.map((route) => this.conclusion(route, signal, until))));
  }

  conclusion(route: Route, signal: AbortSignal, until = this.#parts.clock.now() + this.pace.fetchMs): Promise<Fetched> {
    const path = `/show?${queryOf({ sid: route.name, extract: "result" })}`;
    const ask = async (limitMs: number) => {
      const told = await this.#ask(route, { path, limitMs, signal });
      const isOdd = told.status === 200 && typeof told.said.get("found") !== "boolean";
      const { status, said, isFromNode, again } = isOdd ? failed(route.node, 502, "invalid answer from node", "it does not say whether there is a conclusion", false) : told;
      return { status, body: Object.fromEntries(said), ...(isFromNode ? {} : { again }) };
    };
    return fetchConclusion({ ask, isLater: this.#messages.since(sidOf(route)), clock: this.#parts.clock, until, ends: [signal] });
  }

  /** Asks all nodes at the same time. Null if there are none, or if another paihuo asks. */
  async list(caller: Caller, what: "targets" | "sessions" | "pending"): Promise<FarList | null> {
    const nodes = caller.hop ? [] : await this.#parts.nodes.all();
    if (nodes.length === 0) return null;
    const [kind, limitMs] = [what === "targets" ? what : "sessions", this.pace.listMs] as const;
    const all = await this.#whileThere(caller, (signal) => {
      return Promise.all(nodes.map((node) => this.#ask({ node, name: "" }, { path: `/${what}`, limitMs, signal })));
    });
    const found = nodes.flatMap((node, n) => {
      const told = all[n];
      return told === undefined ? [] : [{ name: node.name, ...rowsIn(node, kind, told, (sid) => this.#parts.store.get(sid)) }];
    });
    return { rows: found.flatMap(({ rows }) => rows), states: new Map(found.map(({ name, state }) => [name, state])) };
  }

  /**
   * Begins nothing more, and waits a moment for the answers to what has gone out: what runs there
   * should be known here. After that there are none, so that whoever waits for them is over, too.
   */
  async close(): Promise<void> {
    this.#closing.abort();
    await within(this.#parts.clock, STOP_MS, Promise.allSettled(this.#underWay));
    this.#closed.abort();
  }

  async #about(caller: Caller, sid: string, ask: (route: Route) => Promise<Answer>): Promise<Answer | null> {
    const place = await this.placeOf(sid, caller.hop);
    return isRoute(place) ? ask(place) : place;
  }

  /** For what only the caller wants to know: it ends when he leaves. Throws the reason of that. */
  async #whileThere<T>(caller: Caller, work: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const { signal, drop } = firstOf(caller.gone, this.#parts.ending);
    try {
      const found = await work(signal);
      caller.gone.throwIfAborted();
      return found;
    } finally {
      drop();
    }
  }

  async #untilAnswered(work: Promise<Answer>): Promise<Answer> {
    this.#underWay.add(work);
    try {
      return await work;
    } finally {
      this.#underWay.delete(work);
    }
  }

  /** For what may make an agent work: an error says that it may have done so. */
  #tell(route: Route, path: string, body: JsonObject): Promise<Told> {
    return this.#ask(route, { path, body, limitMs: this.pace.callMs, notSure: MAY_RUN, signal: this.#closed.signal });
  }

  async #answer(route: Route, question: NodeQuestion): Promise<Answer> {
    return passOn(route.node, await this.#ask(route, question));
  }

  #ask({ node }: Route, question: NodeQuestion): Promise<Told> {
    return askNode(this.#parts, node, question);
  }
}
