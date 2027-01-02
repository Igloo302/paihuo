# paihuo in TypeScript / paihuo 的 TypeScript 版

**English** | [中文](#中文)

This folder is the next version of `paihuo.py`, written step by step. **It is not finished, and `install.sh` leaves it out.** Until it can do everything, `paihuo.py` is the one to use. Those who want to try it switch to it with `paihuo server ts`, and back with `paihuo server python`: see "Try the new server" in the [README](../README.md).

It works in the same folder with the same files, so both versions can take turns: what one has written, the other one reads. Never both at once: they share the lock `paihuo.lock`, and the second one ends with an error.

**Stop it before you edit `registry.json`.** This version reads the file only at the start and then writes over it, so a change made meanwhile is lost. `paihuo.py` reads it at every request.

## What it can do now

It opens a folder of paihuo, hands out tasks to `acp:`, `cli:` and `a2a:` targets, to plugins, to Vibe Island and to other machines, and answers in the words of `paihuo.py`:

- `POST /start`, `/send` and `/stop` for the commands in `cli-targets.json`, with everything that the README says under "CLI config": conversations that go on, `extract`, `error`, `timeout`, and `folder` with the rules of `PAIHUO_FOLDERS`. Four run at the same time
- the same for the agents in `acp-targets.json`, which stay between their turns: `permission`, `timeout`, and conversations that go on after the end of their agent if it can open them again. Four sessions are open at the same time. An idle one ends after 15 minutes. If somebody needs its place, it ends earlier, but only if it can be opened again, if its last turn has failed, or if it is part of a batch or comes from an A2A client
- the same for plugins, with everything in [docs/plugins.md](../docs/plugins.md): the manifest and `plugins.json` with all their checks, `accepts`, `multi_turn`, `concurrent`, `env`, and the files that a plugin hands back. They share the four places with the `acp:` targets
- the same for the agents in `a2a-targets.json`, with everything that the README says under "A2A targets": both versions of the protocol, tokens, questions that an agent asks, and conversations that go on after a restart. Four turns run at the same time. An idle session needs no place, and only `/stop` and `/archive` end it
- the same for Vibe Island, by way of its command `~/.vibe-island/bin/island`: its targets and sessions are in all lists, waits and batches, and `/usage`, `/earlier`, `/find`, `/tasks`, `/inbox`, `/resume` and `/restart` are there for it. If it is not installed, not open or broken, the answers say so, and everything else goes on
- it takes tasks from A2A clients: `/a2a/<target>/` for each `acp:` and `cli:` target of this machine, with everything that the README says under "A2A server": the card, both versions of the protocol, conversations that go on, lists and cancels
- it uses the paihuo of other machines, with everything that the README says under "Several machines": `nodes.json`, targets and sessions named `<node>/...` in all routes, lists, runs and batches, and never a second hop. Either version can be the other machine
- `node ts/src/main.ts --check-plugin <folder> [--target <name>] [--prompt <text>]`, which says the same as `paihuo.py --check-plugin`. The `plugins/` and the tokens that it looks at are those of the folder that it is called in
- several tasks in one call: `POST /start` with `tasks`, `max_concurrent`, `task_timeout` and `wait`, as [SPEC.md](../SPEC.md) has it. A task without a free place waits in line for one
- `GET /health`, `/targets`, `/sessions`, `/pending`, `/show` (also `extract=result`), and `POST /archive`
- `GET /wait` with `sid`, `sids` or `run`, `summary` and `timeout`
- `POST /mcp` with all tools. What comes later says so, as an error of the tool
- the key, `Origin`, sizes of bodies and wrong requests; see [SPEC.md](../SPEC.md)
- at the start it settles what a stop or a crash has left, and removes old sessions (`PAIHUO_KEEP_DAYS`)
- at its end it ends all agents with everything that they have started. After `kill -9` a command goes on, and so may an agent of an `acp:` target or a plugin until the end of its turn. The next paihuo sends nothing to their sessions until they are over

And one thing that `paihuo.py` cannot do:

- `POST /transcript`, the original text of a conversation as a file; see below

## What it cannot do yet

- `grokbot:desktop`, `gemini:web` and `doubao:desktop` are not here: they are to become plugins. Until then a task for one of them is `400`, and a message or a stop for an old session of theirs is `501`.
- `POST /transcript` for a session on another machine or of Vibe Island is `501`. For one on another machine, ask the paihuo there.
- It has no command of its own. That of the Python version works with it: `run`, `wait`, `show`, `send`, `cancel`, `sessions`, `targets` and `status`.
- With `nohup` it still ends with its terminal.
- Windows is refused.

## The original text of a conversation

You have talked something over with Claude Code or Codex, and another agent should go on with it. This writes the conversation into a file, word for word. No model is called, and nobody gets a message.

```bash
KEY=$(cat /tmp/paihuo-copy/api-key.txt)
# one that paihuo has started
curl -H "Authorization: Bearer $KEY" -d '{"sid": "cli-..."}' http://127.0.0.1:18977/transcript
# one of your own, by its id in Claude Code or Codex
curl -H "Authorization: Bearer $KEY" -d '{"target": "cli:claude", "native_id": "..."}' http://127.0.0.1:18977/transcript
```

The answer has the path of the file, its size and how much is in it, never the text:

- `full`: every message of the user and of the assistant, whole
- `partial`: something is missing, and `reason` says what
- `latest-turn`: only what paihuo itself has, its log of the latest turn. That is so for all targets but Claude Code, Codex, and those of Vibe Island and of other machines

The files are in `handoffs/`, and what is in them is in [SPEC.md](../SPEC.md), section 2.5. Most of a file is what tools have read, so look at its size first, and take only the words if they are enough:

```bash
# who has said what, and what the user has answered or decided in between
jq -r '.turns[] | .role as $role | .text as $text | (.parts // [{type: "text"}])[]
  | if .type == "text" then "\($role): \($text)"
    elif .with_user then "\(.type): \(.text // .input)" else empty end' handoffs/ho_....raw.json
```

Good to know:

- **Where the id of a conversation is:** both programs show it with `/status`. For Claude Code it is also the name of the file, `~/.claude/projects/<project>/<id>.jsonl`.
- **Ask the user before another model gets the text.** It has what was said and what tools have read, and there may be keys in it. Accounts, costs, system prompts and settings are left out.
- It reads only the conversation that you name. It cannot search or list any.
- Of an edited conversation it takes the last version. After a compaction it takes the original messages, not the summary.
- Not everything that the user says is a message. What he answers to a question or to a plan, and why he refuses something, is in `parts` with the mark `with_user`.
- Pictures are left out, and only named. If the user has sent one, the conversation is `partial`.
- If a conversation has not changed since the last time, you get the same file. If it has, you get a new one. The last three stay, because somebody may still be reading them. Of a `latest-turn` all stay: the log of an earlier turn is gone.
- To take something out of a file, change a copy. A file that was changed is written anew when somebody asks for it again.
- The files go with their session (`PAIHUO_KEEP_DAYS`), and those without a session after the same time. Without that setting they stay until you delete them.
- `CLAUDE_CONFIG_DIR` and `CODEX_HOME` count if paihuo is started with them.
- Neither program describes its files, and they change. What paihuo does not know makes a conversation `partial`, with a number and a name.
- Not there yet: pasted text, the address of a web page, conversations of other programs in full, a command of `paihuo`, and a tool for MCP.

## Run it

It needs Node 22.18 or newer, and on Linux the program `flock`, which is part of util-linux. There are no packages to install. It runs next to your paihuo if it has a folder and a port of its own:

```bash
mkdir /tmp/paihuo-ts
cp ~/.paihuo/acp-targets.json ~/.paihuo/cli-targets.json /tmp/paihuo-ts/
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-ts
```

A path in these files that does not begin with `/` or `~`, such as `examples/mock_acp.py`, counts from the new folder. For your plugins, copy `plugins.json` and the folder `plugins/` too. Then, in another terminal and also from the root of the repository:

```bash
export PAIHUO_HOME=/tmp/paihuo-ts PAIHUO_PORT=18977
python3 paihuo_cli.py targets
python3 paihuo_cli.py run cli:codex "What is in this folder?"
python3 paihuo_cli.py sessions
```

It makes the files that are missing in its folder, also a key of its own. Without a folder it uses the one it is called in. To see your old sessions in it, copy the whole folder instead, while your paihuo does not run; such a copy has your key too, so delete it afterwards.

## Test it

```bash
cd ts && node --test 'test/*.test.ts'   # about a minute; needs python3 and the rest of the repository
python3 -m unittest tests.test_ts       # the same from the root, as CI does it, the vectors, and tests of the Python version against this one
# One of these alone:
PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_cli -v
# With a stand-in for Vibe Island in it:
PAIHUO_TEST_SERVER="node --import ts/test/ps-preload.ts ts/src/main.ts" python3 -m unittest tests.test_show -v
```

- `test/side.test.ts` sends about 1,700 requests to `paihuo.py` and to this version. `test/side-cli.test.ts`, `test/side-acp.test.ts`, `test/side-a2a.test.ts` and `test/side-plugins.test.ts` give both the same tasks for stand-ins of agents: quick, slow, silent, loud, failing and deaf ones, `test/side-batches.test.ts` several of them in one call, `test/side-island.test.ts` tasks for a stand-in of Vibe Island, and `test/side-a2a-server.test.ts` as an A2A client does it. There each version is the agent of the other one, too. In `test/side-nodes.test.ts` each is the other machine for itself and for the other version, and both ask machines that are broken, slow or hostile. `test/side-together.test.ts` has sessions of their own, of another machine and of Vibe Island in the same questions, while one after the other fails. `test/check.test.ts` lets both check the same plugins. Answers, `registry.json` and logs have to be equal. Where they differ, the lists `DIFFERENT` say why. What they do not show is below.
- `test/*_vectors.json` is what `paihuo.py` makes of hard inputs. After a change there, write them again: `python3 ts/test/vectors.py > ts/test/vectors.json`, and the same for `a2a_vectors`, `a2a_server_vectors`, `acp_vectors`, `cli_vectors`, `core_vectors`, `http_vectors`, `island_vectors`, `node_vectors` and `plugin_vectors`.
- With `PAIHUO_TEST_SERVER`, the tests of `ServerCase` and those with several machines start that server instead of `paihuo.py`; the others still try `paihuo.py`. A test that reaches into the module of `paihuo.py` is skipped and says why ([tests/outside.py](../tests/outside.py)). `tests/test_ts.py` has a list of those that pass; it runs only a few of what `ts/test` compares with `paihuo.py` anyway.
- `test/pack.test.ts` and `test/pack-bundle.test.ts` try the packages that are described below. The second one needs esbuild, and is skipped where nobody has installed it.
- `npm run check` checks the types, after an `npm install`.

## Make the packages

Nothing is published yet, and `install.sh` does not know this version. But this is how the packages for it are made, and `paihuo server ts dist/paihuo-<platform>.tar.xz` switches your own paihuo to one of them:

```bash
cd ts
npm install                     # esbuild and TypeScript, for whoever builds; paihuo itself needs no packages
npm run build                   # everything, into ts/dist; the first time it fetches Node for four platforms, more than 100 MB
npm run build -- darwin-arm64   # the archives for one platform only
npm run build -- bundle         # no archives; this fetches nothing
```

It also needs `git`, `tar` and `xz`. For each platform it takes about half a minute. In `ts/dist` there is then:

- `paihuo.mjs`, the whole program in one file. esbuild makes it of `src/`. It is not minified, so everybody can read it, and the names in a trace are ours.
- `paihuo-<platform>.tar.xz` and the same as `.tar.gz`, for macOS and Linux, each for arm64 and x64. In it is one folder `paihuo` with `node`, the official Node 24, unchanged; its licence `LICENSE.node`; `RUNTIME`, which says its version; `paihuo.mjs`; and what `install.sh` puts next to the Python version too: `examples/`, `docs/`, `skills/`, `AGENTS.md` and the example configs. `./node paihuo.mjs <folder>` starts it. In `~/.paihuo/app`, where `paihuo server ts` puts all of this, `node` is called `paihuo`, so that `killall node` does not end it.
- `npm/`, a folder that `npm publish` could take: the same without Node, for `npx` and the user's own Node.
- `SHA256SUMS`, for `shasum -a 256 -c SHA256SUMS`, and `RUNTIME` once more.
- `paihuo.mjs.map`, which is in no package. It leads from a trace back to `src/`: take the version that the user has, build it, and

  ```bash
  node pack/main.ts where < trace.txt    # paihuo.mjs:5123:11 becomes src/core/batches.ts:46:11
  ```

Good to know:

- **The same sources give the same bytes**, in every folder and on every computer, and no file has a date or a path of yours in it. So anybody can check a release. The one exception: how a `.tar` is compressed depends on the version of `xz` and on the zlib of the Node that builds. If only these sums differ, compare the unpacked `.tar`.
- It takes only the version of esbuild that `package.json` names. `PAIHUO_ESBUILD` names a program in another place, and `PAIHUO_ESBUILD_VERSION=0.27.7` allows it to be that version.
- `pack/SHASUMS256.txt` is the list of nodejs.org for one version, unchanged, and it alone says which Node we take. For a newer Node 24, put its list there, once you have [checked its signature](https://github.com/nodejs/node#verifying-binaries). A Node with another sum is never used.
- The archives of Node stay in `ts/.cache/node`, or where `PAIHUO_NODE_CACHE` says. `PAIHUO_NODE_MIRROR` is another server than `https://nodejs.org/dist`. You can also put them there yourself.
- Only files that git knows get into a package, but as they are in your folder now.
- To run a test of `ServerCase` against an unpacked archive, give it both files: `PAIHUO_TEST_SERVER="/tmp/x/paihuo/node /tmp/x/paihuo/paihuo.mjs" python3 -m unittest tests.test_cli -v`.

What is missing: the switch for everybody in `install.sh`, updates, a command `paihuo` in the packages, a lock file for the tools, a job of CI that builds and tries the archives on each platform, and Windows.

## What is different on purpose

- What `paihuo.py` refuses with a page of HTML is JSON here, like all other errors. Answers are HTTP/1.1, still with one request per connection. A slow answer to an A2A client comes in chunks, so that it can tell if something is missing.
- A request has five minutes to arrive. After that the answer is `408`, and nothing is carried out.
- What is not ASCII in an address has to be percent-encoded, and `curl` does not do that by itself: `curl -G --data-urlencode "q=..."` does. Else the answer is `400`, for the parser of Node takes no such address. `paihuo.py` reads it as UTF-8.
- A wait ends when its client leaves. In a list of MCP messages, those after it are not carried out then. A client that only closes its half of the connection still gets its answer. But if that takes longer than half a second, `100 Continue` comes before it, up to two times: only by writing can paihuo tell the two apart. If such a client leaves more than a second later, that is noticed only at the end of its wait.
- Whoever waits for a turn when paihuo ends is told how it has ended. All others who wait get `503` with `paihuo is stopping`; `paihuo.py` cuts them off.
- A `registry.json` that cannot be read is kept as `registry.json.unreadable-<time>`, and stderr says so. If it is a link to a file that is not there, paihuo does not start.
- `NaN` or a number beyond all limits, such as `1e999`, counts as missing, in a config file and in a request. So a target with such a `timeout` gets the usual one; `paihuo.py` leaves the target out. Over A2A both are refused, as in `paihuo.py`. In what Vibe Island says they become `null`.
- JSON that is nested more than 500 levels deep is not read: in a request it is `400`, and an answer of Vibe Island counts as broken. How many levels `paihuo.py` reads depends on its Python.
- Of a log only the last 32 MB are read, so a `RESULT:` line before them is not found. If the last line alone is longer, its first 32 MB are read. The first MB of the log is read too, for the id of the conversation and the preview. An A2A client only hears of such a log that more than so many characters are missing, not how many.
- So JSON that is longer than 32 MB in one piece cannot be read. The turn ends with `FAIL extract`, and if the id of the conversation is nowhere else, the next `/send` gets `410`.
- A conclusion has at most 2,000,000 characters, the first ones. `paihuo.py` keeps a last line of 100 MB as it is, and then every list has it.
- A place that gets free goes to the task that has stood in line for longest. As long as one does, a single `/start` or `/send` gets `429`; with `paihuo.py`, whoever asks at the right moment comes first.
- The time of a turn begins when it is written down, a moment before its command starts. After a time limit it ends with the command, and not with what the command has started.
- An agent of an `acp:` target or a plugin that is asked to end its turn because of a time limit has three seconds for that, as with `/stop`. With `paihuo.py` these three seconds always pass, also if the agent has long obeyed.
- If the process of such an agent ends between two turns while something that it has started still holds its output open, its session is over a second later. `paihuo.py` notices that only at the next message.
- A turn of such an agent is over with the answer to its prompt. If it goes on to talk at once, that gets into the log, but not into the conclusion. In `paihuo.py` it may.
- An answer of such an agent with a list or an object for an `id` is skipped, like all others that nobody has asked for. In `paihuo.py` the turn fails.
- A message of such an agent that is nested more than 1,000 levels deep ends the turn with `FAIL acp message nested too deeply`. `paihuo.py` reads as many levels as its Python can: about 980 with 3.9, and far more with 3.14.
- If `plugins.json` or a `plugin.json` is no JSON, what is wrong with it is said in our own words, with the line and the column. `paihuo.py` has those of its Python, and each version of Python has others. A file of more than 50 MB is not read.
- If a plugin hands back a file after the answer to its prompt, the file is not listed, and a line on stderr says so. In `paihuo.py` it is mostly not listed either, but nothing says so.
- A plugin gets `SHLVL=1`, although that is not in the list of its variables, and an agent of an `acp:` target gets it if paihuo has no such variable. Their input is a socket here, and `bash` would take that for a login from another computer and read `~/.bashrc`.
- If the certificate of an A2A agent or of another machine is wrong, the reason is in the words of Node. Whom it trusts is a list of its own, or the file in `SSL_CERT_FILE`, and not what the system trusts.
- An answer of an A2A agent that is nested more than 1,000 levels deep ends the turn with `FAIL invalid answer: nested too deeply`. How many levels `paihuo.py` reads depends on its Python.
- If an A2A agent refuses the `contextId` that paihuo has made up, paihuo does not use it any more. `paihuo.py` tries it again with the next message if the agent has then answered without a task and without a context of its own.
- If somebody stops a turn with an A2A agent before its message has gone out, the message is not sent.
- If the disk is full at the end of its task, the conclusion of an A2A agent, or its reason for a failure, is not lost: it is written later. The rest of its answer may be missing from the log. If the log cannot be written and there is no conclusion, the turn ends with `FAIL paihuo cannot write`. `paihuo.py` ends it so whenever the log cannot be written.
- The line that says that an A2A agent may still be working is in the log also if that is full.
- If the disk is full when the task of an A2A client ends, the client is told how it has ended, and that is written later. For `paihuo.py` the task is at work until there is room.
- A `token_file` has to be a file, not a pipe, and its first line has at most 65,536 bytes.
- If somebody leaves who waits for a session on another machine, the question to that machine ends, too. `paihuo.py` goes on asking until the time is up.
- If paihuo ends while a task or a message is on its way to another machine, it waits up to three seconds for the answer, so that the session is known here. After that the answer is `504` and says that the task may be running. `paihuo.py` cuts off whoever waits.
- If paihuo has seen that a task of a batch is over on another machine or in Vibe Island, and its session gets another message from here before the conclusion has been fetched, the task has failed. `paihuo.py` may give it the conclusion of the later turn.
- The command of Vibe Island always runs in the folder of paihuo and gets no input. With `paihuo.py` it has the folder and the input with which paihuo was started. For the service that is the same.
- If that command ends while something that it has started still holds its output open, the answer is there a second later. `paihuo.py` waits for the end of all until the time limit, and then says `timeout`.
- Of an answer of Vibe Island only the first 16 MB are read. A list that is longer counts as broken.
- When paihuo ends, a command of Vibe Island has three seconds to finish: it may just be handing over a task. Then it is ended, but not what it has started, and whoever waits for it gets `503`. With `paihuo.py` it goes on, and whoever waits for it is cut off at once.
- In a wait for several sessions, the conclusions from other machines and from Vibe Island are fetched at the same time, with no more than four commands of Vibe Island at once. `paihuo.py` fetches those of other machines first and then asks Vibe Island for one after the other. If that hangs, each of them can take a minute.
- In such a wait, a session on another machine or in Vibe Island that is over is not looked at again, as in `paihuo.py`. If it gets another message while the others go on, its row still says `done`, with the conclusion of the later turn, or with none as long as that runs. Only a message that goes out while the conclusions are fetched is noticed: then the row says that the conclusion could not be fetched. `paihuo.py` does not notice that either.
- If the list of sessions of Vibe Island cannot be read, every wait passes on what its command has written to stderr. `paihuo.py` does that only in a wait for one session.
- If the disk does not take the record of a session that has begun on another machine or in Vibe Island, `registry_error` has the words of this version, and the path of a file may be in them.
- Only a command line with `--check-plugin` in it is read as `paihuo.py` reads it. Of all others the only word is the folder of paihuo, and anything else that begins with `-`, `--help` too, is refused with `2`. `--version` says which version this is, with its Node and the platform, and starts nothing. `--instead-of <folder>/paihuo.py` is how the command `paihuo` names the folder: it finds the process by that path, and so does an old version of it.
- The command `paihuo` does not pass on a `NODE_OPTIONS` of your terminal to this server, so agents do not get it either. One that you add to the service file counts.
- Of `~name/...`, in a config or as a `folder`, only the user's own name is known.
- Node reads variables only as UTF-8. If a value is something else, the agents get U+FFFD in it, and a variable with such a name does not reach them.
- The agents get the limit for open files that Node has raised for itself, not the one that paihuo was started with. Signals that were ignored or blocked when paihuo was started work as usual in them.

## Where things are

`src/main.ts` starts it. `src/ingress/` turns bytes into requests, `src/core/` does the work and knows nothing of HTTP, `src/os/` has what differs between systems, and between Python and JavaScript. Only `node:` modules are used, no packages. `pack/` makes what users will install, and is in none of it.

### Ingress / Core boundary

`src/ingress/transport.ts` separates concrete transports from route dispatch and `Core`:

- **Transport / Ingress (`Transport`, `Ingress`):** `src/ingress/listen.ts` (`loopbackTransport` / `listen`, bound strictly to `127.0.0.1`) and `src/ingress/exchange.ts` are the only modules in `src/ingress/` that touch `node:http` or sockets. `routes(core, auth, say)` accepts any `Request` and returns a `Reply`, so it runs identically over loopback HTTP, an in-memory `Request` transport, or a future relay/tunnel adapter.
- **Pluggable authentication (`Authenticator`, `AuthDecision`):** `routes()` authenticates requests through an `Authenticator` (`keyAuthenticator(key, options?)` by default) that maps a `Request` to a `Caller` (`hop`, `may`, optional `name`, `gone`) without leaking raw headers or tokens into `Core`. Future multi-key scopes (such as `Caller.may = { inbox: name }`) plug in at `Authenticator` without changing `Core` or HTTP route dispatch.
- **Default-off `CallerIdentity` (`trustedProxy`):** `trustedProxy` is currently a programmatic code-level option on `keyAuthenticator(key, options?)` (disabled in `src/main.ts`, with no environment variable or config flag yet). By default (`trustedProxy: null` / omitted), proxy headers (`X-Forwarded-For`, `X-Forwarded-User`, `Tailscale-User-Login`, etc.) are never read or trusted, and `Caller.name` stays `undefined`. Only when explicitly configured (a non-credential header name or callback) is `Caller.name` populated, failing closed on duplicate or comma-folded headers and sanitizing the value (control, format/Bidi, lone-surrogate, and line-separator characters stripped, trimmed, non-empty, capped to 128 characters).

---

## 中文

这个目录是 `paihuo.py` 的下一个版本，一步一步在写。**还没写完，`install.sh` 也不会装它。** 在它什么都能做之前，请继续用 `paihuo.py`。想试用的人可以用 `paihuo server ts` 换过来，用 `paihuo server python` 换回去，见主 [README](../README.md) 的「试用新版服务」。

它用同一个目录、同样的文件，所以两个版本可以轮着用：一个写下的，另一个读得懂。但不能同时运行：两者用同一把锁 `paihuo.lock`，后启动的那个会报错退出。

**改 `registry.json` 之前先停掉它。** 这个版本只在启动时读一次，之后直接覆盖，运行期间手工改的内容会丢。`paihuo.py` 则是每个请求都重新读。

### 现在能做什么

打开一个 paihuo 目录，把任务派给 `acp:`、`cli:`、`a2a:` 目标、插件、Vibe Island 和其他机器，用词和 `paihuo.py` 一样：

- `POST /start`、`/send`、`/stop`，用于 `cli-targets.json` 里的命令，主 README「CLI 配置」一节写的都支持：接着说、`extract`、`error`、`timeout`，以及 `folder` 和 `PAIHUO_FOLDERS` 的规则。最多同时运行四个
- `acp-targets.json` 里的 agent 也一样，它们在两轮之间不退出：支持 `permission`、`timeout`；agent 退出以后，只要它自己能重新打开对话，就还能接着说。最多同时开四个会话，空闲 15 分钟会结束。别人需要位置时会更早结束，但只限于能重新打开的、上一轮失败的、属于一批任务的，或者由 A2A 客户端派来的会话
- 插件也一样，[docs/plugins.md](../docs/plugins.md) 里写的都支持：清单和 `plugins.json` 以及所有检查、`accepts`、`multi_turn`、`concurrent`、`env`，还有插件交回的文件。插件和 `acp:` 目标合用那四个位置
- `a2a-targets.json` 里的 agent 也一样，主 README「A2A 目标」一节写的都支持：两个协议版本、token、对方提问后再回答、重启以后接着说。最多同时运行四轮。空闲的会话不占位置，只有 `/stop` 和 `/archive` 会结束它
- Vibe Island 也一样，通过它的命令 `~/.vibe-island/bin/island`：它的目标和会话会出现在所有列表、等待和批量任务里，`/usage`、`/earlier`、`/find`、`/tasks`、`/inbox`、`/resume` 和 `/restart` 也都能用。没装、没打开或者出错时，回答里会写明，其他目标照常工作
- 接 A2A 客户端派来的任务：这台机器上的每个 `acp:` 和 `cli:` 目标都有自己的地址 `/a2a/<target>/`，主 README「A2A 入口」一节写的都支持：Agent Card、两个协议版本、接着说、列出任务和取消任务
- 使用其他机器上的 paihuo，主 README「多台机器」一节写的都支持：`nodes.json`，所有接口、列表、`run` 和成批任务里的 `<node>/...` 目标和会话，而且最多转发一次。对方那台机器用哪个版本都行
- `node ts/src/main.ts --check-plugin <目录> [--target <目标>] [--prompt <文本>]`，说的和 `paihuo.py --check-plugin` 一样。它看的 `plugins/` 和 token 变量，是运行它时所在目录里的
- 一次派多个任务：`POST /start` 带 `tasks`、`max_concurrent`、`task_timeout` 和 `wait`，规则见 [SPEC.md](../SPEC.md)。没有空位的任务会排队等
- `GET /health`、`/targets`、`/sessions`、`/pending`、`/show`（包括 `extract=result`），以及 `POST /archive`
- `GET /wait`，可以用 `sid`、`sids` 或 `run`，以及 `summary` 和 `timeout`
- `POST /mcp`，工具都在。还没写好的部分会照实说，算作工具报错
- 密钥、`Origin`、请求体大小、写错的请求，都按 [SPEC.md](../SPEC.md) 处理
- 启动时收拾上次停止或崩溃留下的会话，并清理旧会话（`PAIHUO_KEEP_DAYS`）
- 退出时结束所有 agent，连同它们启动的进程。被 `kill -9` 时命令会继续跑，`acp:` 目标的 agent 和插件也可能把这一轮做完。在它们结束之前，下一个 paihuo 不会往这些会话里发消息

还有一件 `paihuo.py` 做不到的事：

- `POST /transcript`：把一段对话的原文写成文件，见下文

### 还不能做什么

- 没有 `grokbot:desktop`、`gemini:web` 和 `doubao:desktop`：它们会改成插件。在那之前，派给它们的任务回答 `400`，给它们的旧会话发消息或者叫停则回答 `501`。
- 对其他机器上的会话和 Vibe Island 的会话，`POST /transcript` 回答 `501`。其他机器上的，直接问那台机器上的 paihuo。
- 没有自己的命令行。Python 版的命令可以配合它用：`run`、`wait`、`show`、`send`、`cancel`、`sessions`、`targets` 和 `status`。
- 用 `nohup` 启动，终端关掉时它还是会退出。
- 不支持 Windows，会直接拒绝启动。

### 对话原文

你和 Claude Code 或 Codex 把一件事聊完了，想让另一个 agent 接着做。这个接口把对话一字不差地写进一个文件。不调用模型，也不给任何人发消息。

```bash
KEY=$(cat /tmp/paihuo-copy/api-key.txt)
# paihuo 派出去的会话
curl -H "Authorization: Bearer $KEY" -d '{"sid": "cli-..."}' http://127.0.0.1:18977/transcript
# 你自己开的对话，写它在 Claude Code 或 Codex 里的编号
curl -H "Authorization: Bearer $KEY" -d '{"target": "cli:claude", "native_id": "..."}' http://127.0.0.1:18977/transcript
```

回答里有文件的路径、大小和完整程度，不会有原文：

- `full`：用户和助手说的每一条都在，一字不缺
- `partial`：缺了一些，`reason` 里写着缺什么
- `latest-turn`：只有 paihuo 自己手里的，也就是最近一轮的日志。除了 Claude Code、Codex，以及 Vibe Island 和其他机器上的目标，其他的目前都是这样

文件在 `handoffs/` 里，格式见 [SPEC.md](../SPEC.md) 第 2.5 节。里面大部分是工具读到的内容，所以先看大小；只要说过的话，就这样取：

```bash
# 谁说了什么，加上用户中途的回答和决定
jq -r '.turns[] | .role as $role | .text as $text | (.parts // [{type: "text"}])[]
  | if .type == "text" then "\($role): \($text)"
    elif .with_user then "\(.type): \(.text // .input)" else empty end' handoffs/ho_....raw.json
```

几点说明：

- **对话编号在哪看：** 两个程序里都可以输入 `/status`。Claude Code 的编号也就是文件名：`~/.claude/projects/<项目>/<编号>.jsonl`。
- **把全文交给别的模型之前，先问用户。** 里面有说过的话，也有工具读到的内容，可能带着密钥。账号、费用、系统提示词和设置不会写进去。
- 只读你点名的那一段，不能搜索，也不会列出别的对话。
- 改过的对话取最后一版。压缩过的对话取原来的消息，不取摘要。
- 用户说的话不全是消息。他对提问和计划的回答、拒绝某一步的理由，都在 `parts` 里，带 `with_user` 标记。
- 图片不导出，只写明这里有一张。用户自己发过图片的，标 `partial`。
- 对话没变，再要一次还是同一个文件。变了就写一个新的，每段对话留最近三个，因为可能还有人在读。`latest-turn` 的全部留着，因为之前几轮的日志已经没了。
- 想删掉文件里的某些内容，请改副本。原文件被改过，下次再要时会重新写一遍。
- 文件跟着会话一起清理（`PAIHUO_KEEP_DAYS`），没有会话的过同样的天数也会清理。没设这个变量，它们会一直在，直到你自己删掉。
- 启动 paihuo 时带的 `CLAUDE_CONFIG_DIR` 和 `CODEX_HOME` 都算数。
- 这两个程序都没有公开自己的文件格式，而且会变。遇到不认识的内容，标 `partial`，并写明有几条、叫什么。
- 还做不到：粘贴的文字、网页地址、其他程序的完整对话、`paihuo` 命令、MCP 工具。

### 运行

需要 Node 22.18 或更新的版本；Linux 上还要有 `flock` 这个程序（util-linux 自带）。不用装任何依赖包。给它单独的目录和端口，就能和你正在用的 paihuo 同时运行：

```bash
mkdir /tmp/paihuo-ts
cp ~/.paihuo/acp-targets.json ~/.paihuo/cli-targets.json /tmp/paihuo-ts/
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-ts
```

这两个文件里不以 `/` 或 `~` 开头的路径，例如 `examples/mock_acp.py`，从新目录算起。要试你的插件，把 `plugins.json` 和 `plugins/` 目录也复制过去。然后在另一个终端里，同样在仓库根目录：

```bash
export PAIHUO_HOME=/tmp/paihuo-ts PAIHUO_PORT=18977
python3 paihuo_cli.py targets
python3 paihuo_cli.py run cli:codex "这个目录里有什么？"
python3 paihuo_cli.py sessions
```

它会在自己的目录里建好缺的文件，包括一把自己的密钥。不写目录时就用当前目录。想在里面看到旧会话，就在你的 paihuo 停着的时候复制整个目录；这样的副本里也有你的密钥，试完请删掉。

### 测试

```bash
cd ts && node --test 'test/*.test.ts'   # 大约一分钟；需要 python3 和仓库里的其他文件
python3 -m unittest tests.test_ts       # 在仓库根目录跑，和 CI 一样，还会检查对照数据，并用 Python 版的测试来测这个版本
# 只跑其中一个：
PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_cli -v
# 里面有假 Vibe Island 的测试：
PAIHUO_TEST_SERVER="node --import ts/test/ps-preload.ts ts/src/main.ts" python3 -m unittest tests.test_show -v
```

- `test/side.test.ts` 把大约 1700 个请求同时发给 `paihuo.py` 和这个版本；`test/side-cli.test.ts`、`test/side-acp.test.ts`、`test/side-a2a.test.ts` 和 `test/side-plugins.test.ts` 让两边把同样的任务派给各种假 agent：快的、慢的、不出声的、话特别多的、失败的、叫不停的；`test/side-batches.test.ts` 则一次派好几个；`test/side-island.test.ts` 把任务派给一个假的 Vibe Island；`test/side-a2a-server.test.ts` 像 A2A 客户端那样派任务，还让两个版本互相当对方的 agent；`test/side-nodes.test.ts` 让两个版本互相当对方的「另一台机器」，再让它们一起去问坏掉的、很慢的和有恶意的机器；`test/side-together.test.ts` 把自己的、另一台机器的和 Vibe Island 的会话放在同一个问题里，再让它们一个接一个出问题；`test/check.test.ts` 让两边检查同样的插件。回答、`registry.json` 和日志都必须一样。不一样的地方，原因写在各自的 `DIFFERENT` 里；它们测不到的写在下面。
- `test/*_vectors.json` 是 `paihuo.py` 对各种难处理的输入给出的结果。改了 `paihuo.py` 之后要重新生成：`python3 ts/test/vectors.py > ts/test/vectors.json`，`a2a_vectors`、`a2a_server_vectors`、`acp_vectors`、`cli_vectors`、`core_vectors`、`http_vectors`、`island_vectors`、`node_vectors` 和 `plugin_vectors` 也一样。
- 设了 `PAIHUO_TEST_SERVER`，基于 `ServerCase` 的测试和有几台机器的测试就会启动那个服务，而不是 `paihuo.py`；其他测试测的仍然是 `paihuo.py`。要用到 `paihuo.py` 模块内部的测试会跳过，并说明原因（见 [tests/outside.py](../tests/outside.py)）。`tests/test_ts.py` 里列了一批能通过的；`ts/test` 本来就在和 `paihuo.py` 对照的内容，那里只留了几个。
- `test/pack.test.ts` 和 `test/pack-bundle.test.ts` 测的是下面说的安装包。后一个需要 esbuild，没装就跳过。
- `npm run check` 检查类型，要先运行 `npm install`。

### 打包

现在什么都没有发布，`install.sh` 也不认识这个版本。不过安装包已经可以这样做出来，再用 `paihuo server ts dist/paihuo-<平台>.tar.xz` 把你自己的 paihuo 换过去：

```bash
cd ts
npm install                     # esbuild 和 TypeScript，只有打包的人需要；paihuo 自己不依赖任何包
npm run build                   # 全部，放进 ts/dist；第一次会下载四个平台的 Node，一共 100 多 MB
npm run build -- darwin-arm64   # 只做一个平台的压缩包
npm run build -- bundle         # 不做压缩包，也不下载任何东西
```

另外还需要 `git`、`tar` 和 `xz`。每个平台大约半分钟。做完以后，`ts/dist` 里有：

- `paihuo.mjs`：整个程序，就这一个文件，由 esbuild 从 `src/` 合成。没有压缩混淆，谁都能读，报错信息里的函数名也还是原来的。
- `paihuo-<平台>.tar.xz`，以及内容相同的 `.tar.gz`：macOS 和 Linux，各有 arm64 和 x64。里面是一个 `paihuo` 目录，有 `node`（官方的 Node 24，原样未改）、它的许可证 `LICENSE.node`、写着它版本的 `RUNTIME`、`paihuo.mjs`，还有 `install.sh` 现在也会放在 Python 版旁边的那些：`examples/`、`docs/`、`skills/`、`AGENTS.md` 和示例配置。用 `./node paihuo.mjs <目录>` 启动。`paihuo server ts` 把这些放进 `~/.paihuo/app`，在那里 `node` 改名叫 `paihuo`，这样 `killall node` 不会把它一起结束。
- `npm/`：可以直接交给 `npm publish` 的目录。内容相同，只是不带 Node，给 `npx` 用，跑在用户自己的 Node 上。
- `SHA256SUMS`：用 `shasum -a 256 -c SHA256SUMS` 核对。旁边还有一份 `RUNTIME`。
- `paihuo.mjs.map`：不进任何安装包，用来把报错位置对应回 `src/`。先切到用户用的那个版本，打好包，然后运行：

  ```bash
  node pack/main.ts where < trace.txt    # paihuo.mjs:5123:11 会变成 src/core/batches.ts:46:11
  ```

几点说明：

- **源码相同，做出来的字节就相同**，和在哪个目录、哪台电脑上无关，文件里也没有日期和你本机的路径。所以谁都可以核对发布的文件。唯一的例外是压缩：结果取决于 `xz` 的版本，以及打包所用 Node 自带的 zlib。如果只有压缩包的校验值不同，请解压后比较里面的 `.tar`。
- 只接受 `package.json` 里写的那个 esbuild 版本。`PAIHUO_ESBUILD` 可以指定别处的程序，`PAIHUO_ESBUILD_VERSION=0.27.7` 表示允许它是这个版本。
- `pack/SHASUMS256.txt` 是 nodejs.org 上某一个版本的校验清单，原样未改；用哪个 Node 只由它决定。要换成更新的 Node 24，先[核对新清单的签名](https://github.com/nodejs/node#verifying-binaries)，再放到这里。校验值对不上的 Node 一律不用。
- 下载的 Node 留在 `ts/.cache/node`，也可以用 `PAIHUO_NODE_CACHE` 换个地方。`PAIHUO_NODE_MIRROR` 可以指定 `https://nodejs.org/dist` 以外的服务器。自己下载好放进去也行。
- 只有 git 里有的文件才会打进去，但内容取的是你目录里现在的样子。
- 想用基于 `ServerCase` 的测试来测解压出来的包，把两个文件都写上：`PAIHUO_TEST_SERVER="/tmp/x/paihuo/node /tmp/x/paihuo/paihuo.mjs" python3 -m unittest tests.test_cli -v`。

还缺：`install.sh` 里给所有人的切换、更新、包里的 `paihuo` 命令、开发工具的 lock 文件、在每个平台上打包并试用的 CI 任务，以及 Windows。

### 有意做得不一样的地方

- `paihuo.py` 用 HTML 页面拒绝的请求，这里和其他错误一样回 JSON。回答用 HTTP/1.1，仍然是一个连接只处理一个请求。给 A2A 客户端的回答如果很慢，会分块发送，这样对方看得出有没有缺一截。
- 一个请求最多用五分钟发完。超时回 `408`，什么都不执行。
- 网址里的非 ASCII 字符（例如中文）要写成百分号编码，`curl` 自己不会做这件事，`curl -G --data-urlencode "q=..."` 会。没有编码就回 `400`，因为 Node 的解析器不收这样的网址。`paihuo.py` 会按 UTF-8 读。
- 客户端走了，它的等待就结束；如果是一组 MCP 消息，排在后面的也不再执行。只关掉自己那一半连接的客户端照样会收到回答，但如果要等半秒以上，前面会先来最多两次 `100 Continue`：不写点东西，paihuo 分不清这两种情况。这样的客户端如果一秒多以后才走，要到等待结束时才会发现。
- paihuo 退出时，等某一轮的客户端会得知它是怎么结束的；其他还在等的会收到 `503` 和 `paihuo is stopping`。`paihuo.py` 会直接断开。
- `registry.json` 读不懂时，原文件留作 `registry.json.unreadable-<时间>`，并在 stderr 里说明。如果它是个链接、指向的文件又不在，paihuo 不会启动。
- 配置文件和请求里的 `NaN`，以及 `1e999` 这种大得离谱的数字，都当作没写。所以 `timeout` 写成这样的目标会用默认时限，而 `paihuo.py` 会跳过这个目标。A2A 请求里的这两种都会被拒绝，和 `paihuo.py` 一样。Vibe Island 的回答里有这两种时，变成 `null`。
- 嵌套超过 500 层的 JSON 不读：请求里有就回 `400`，Vibe Island 的回答里有就当作坏的处理。`paihuo.py` 能读多少层取决于 Python。
- 日志只读最后 32 MB，更早的 `RESULT:` 行找不到。如果光是最后一行就超过这个长度，读的是这一行开头的 32 MB。另外会读日志开头的 1 MB，用来找对话的编号和预览。日志这么长时，A2A 客户端只会得知缺了「超过多少个字符」，不是准确的数目。
- 所以一整段超过 32 MB 的 JSON 读不了：这一轮以 `FAIL extract` 结束；如果对话的编号别处都没有，下一次 `/send` 会得到 `410`。
- 结论最多 2,000,000 个字符，取开头的部分。`paihuo.py` 会把 100 MB 的最后一行原样留下，之后每个列表里都有它。
- 空出来的位置给排队最久的任务。只要有任务在排队，单独的 `/start` 或 `/send` 就会得到 `429`；`paihuo.py` 则是谁碰巧问到谁先得。
- 一轮的耗时从记下它的那一刻算起，比命令启动早一点点。超时的时候算到命令本身结束为止，不算它启动的其他进程。
- `acp:` 目标的 agent 或插件因为超时被要求停下时，和 `/stop` 一样最多有三秒。用 `paihuo.py` 时，哪怕 agent 早就停了，也总要等满三秒。
- 这种 agent 的进程在两轮之间退出、而它启动的东西还占着它的输出时，会话一秒后就结束。`paihuo.py` 要到下一条消息才发现。
- 这种 agent 回答了提示，这一轮就结束。它如果紧接着还说话，会写进日志，但不影响结论。在 `paihuo.py` 里可能会影响。
- 这种 agent 的回答如果用列表或对象当 `id`，会被跳过，和其他没人问过的回答一样。在 `paihuo.py` 里，这一轮会失败。
- 这种 agent 的一条消息如果嵌套超过 1000 层，这一轮以 `FAIL acp message nested too deeply` 结束。`paihuo.py` 能读多少层取决于 Python：3.9 大约 980 层，3.14 多得多。
- `plugins.json` 或 `plugin.json` 不是 JSON 时，哪里不对用的是我们自己的话，带行号和列号。`paihuo.py` 用的是 Python 的原话，每个 Python 版本都不一样。超过 50 MB 的文件不读。
- 插件回答了提示之后才交回的文件不会列出，stderr 里会写一行。`paihuo.py` 通常也不列出，但什么都不说。
- 插件会多得到一个 `SHLVL=1`，虽然它不在插件能拿到的变量清单里；`acp:` 目标的 agent 只在 paihuo 自己没有这个变量时才会得到。这里它们的输入是 socket，不这样做，`bash` 会当成是从别的电脑登录，去读 `~/.bashrc`。
- A2A agent 或其他机器的证书有问题时，原因用的是 Node 的话。信任哪些证书，看的是 Node 自带的清单，或者 `SSL_CERT_FILE` 指定的文件，不看系统信任什么。
- A2A agent 的一个回答如果嵌套超过 1000 层，这一轮以 `FAIL invalid answer: nested too deeply` 结束。`paihuo.py` 能读多少层取决于 Python。
- A2A agent 拒绝了 paihuo 自己生成的 `contextId` 以后，paihuo 不会再用它。`paihuo.py` 在一种情况下会在下一条消息里再试一次：对方随后的回答既没有任务，也没有它自己的编号。
- 消息还没发出去，这一轮就被叫停时，消息不会再发给 A2A agent。
- A2A agent 的任务结束时如果磁盘满了，它的结论（失败时则是原因）不会丢，稍后再写；其余的话可能不在日志里。如果日志写不进去，对方又没有给结论，这一轮以 `FAIL paihuo cannot write` 结束；在 `paihuo.py` 里，只要日志写不进去就是这样。
- 日志已经写满时，最后那行「对方可能还在运行」照样会写进去。
- A2A 客户端的任务结束时如果磁盘满了，客户端照样得知结果，记录稍后再写。在 `paihuo.py` 里，这个任务在腾出空间之前一直显示还在运行。
- `token_file` 必须是普通文件，不能是管道；第一行最多 65,536 字节。
- 等其他机器上某个会话的客户端走了，对那台机器的询问也随之结束。`paihuo.py` 会一直问到时间用完。
- 任务或消息正发往其他机器时 paihuo 退出，会最多等三秒，好让这边记下那个会话。再等不到就回答 `504`，并说明任务可能已经在跑。`paihuo.py` 会直接断开正在等的人。
- 一批任务里，paihuo 已经看到某个任务在其他机器上或 Vibe Island 里结束了，但结论还没取回来，这时这边又往那个会话发了消息，这个任务就算失败。`paihuo.py` 可能会把后面那一轮的结论当成它的。
- Vibe Island 的命令总是在 paihuo 的目录里运行，没有输入。用 `paihuo.py` 时，它的目录和输入就是启动 paihuo 时的那些；作为服务运行时，两者没有区别。
- 这个命令结束了，而它启动的东西还占着它的输出时，回答一秒后就到。`paihuo.py` 会一直等到时限，等不到全部结束就说 `timeout`。
- Vibe Island 的一个回答只读前 16 MB。更长的列表当作坏的处理。
- paihuo 退出时，Vibe Island 的命令还有三秒可以做完，因为它可能正在交出一个任务。之后这个命令会被结束，它启动的东西不动，还在等它的客户端收到 `503`。`paihuo.py` 会让命令继续跑，但马上断开客户端。
- 一次等好几个会话时，其他机器上的结论和 Vibe Island 里的结论同时去取，Vibe Island 的命令最多同时跑四个。`paihuo.py` 先取其他机器的，再一个一个问 Vibe Island；它如果不出声，每一个都可能要一分钟。
- 这样等的时候，其他机器上或 Vibe Island 里已经结束的会话不会再看第二眼，和 `paihuo.py` 一样。别的会话还没结束时又往它那里发消息，它那一行仍然是 `done`，结论是后面那一轮的；那一轮还在跑，结论就是空的。只有取结论的时候发出的消息才会被发现，那一行会说没能取回结论。`paihuo.py` 连这个也发现不了。
- 读不懂 Vibe Island 的会话列表时，所有的等待都会带上它的命令写到 stderr 的话。`paihuo.py` 只在等单个会话时带上。
- 在其他机器上或 Vibe Island 里开始的会话，如果磁盘记不下来，`registry_error` 用的是这个版本自己的话，里面可能有文件的路径。
- 只有带 `--check-plugin` 的命令行才按 `paihuo.py` 的方式解读。其他情况下只能写一个词，就是 paihuo 的目录；其他以 `-` 开头的一律拒绝，退出码 `2`，`--help` 也是。`--version` 说出版本、Node 的版本和平台，什么都不启动。`--instead-of <目录>/paihuo.py` 是 `paihuo` 命令用来指定目录的写法：它靠这个路径找到进程，旧版本的命令也是。
- `paihuo` 命令不会把你终端里的 `NODE_OPTIONS` 传给这个服务，所以 agent 也拿不到。写进服务文件的仍然有效。
- 配置里或者 `folder` 写的 `~名字/...`，只认当前用户自己的名字。
- Node 只按 UTF-8 读环境变量。值不是 UTF-8 时，agent 拿到的里面会有 U+FFFD；名字不是 UTF-8 的变量，agent 拿不到。
- agent 能同时打开多少文件，用的是 Node 给自己调高后的上限，不是启动 paihuo 时的那个。启动 paihuo 时被忽略或屏蔽的信号，在 agent 里恢复正常。

### 文件在哪里

`src/main.ts` 负责启动。`src/ingress/` 把字节变成请求；`src/core/` 做事，不知道 HTTP；`src/os/` 处理各系统之间、Python 和 JavaScript 之间的不同。只用 `node:` 自带的模块，没有依赖包。`pack/` 负责做出用户将来安装的东西，它自己不在里面。

#### Ingress / Core 边界

`src/ingress/transport.ts` 显式隔离了底层传输、鉴权路由与 `Core`：

- **传输层隔离（`Transport` / `Ingress`）：** `src/ingress/` 中只有 `listen.ts`（`loopbackTransport` / `listen`，默认严格绑定 `127.0.0.1`）和 `exchange.ts` 接触 `node:http` 与 socket。`routes(core, auth, say)` 只面向抽象的 `Request` / `Reply`，在本地回环 HTTP、内存 `Request` 传输或未来的中继适配器上行为完全一致。
- **可插拔鉴权（`Authenticator` / `AuthDecision`）：** `routes()` 通过 `Authenticator`（默认为 `keyAuthenticator(key, options?)`）将请求映射为不含原始请求头和密钥的 `Caller`（`hop`、`may`、可选 `name`、`gone`）。后续多密钥作用域（如 `Caller.may = { inbox: name }`）可直接替换 `Authenticator`，无需改动 `Core` 或路由分发。
- **默认关闭的代理身份解析（`CallerIdentity` / `trustedProxy`）：** `trustedProxy` 目前是 `keyAuthenticator(key, options?)` 的代码级编程选项（`src/main.ts` 中默认关闭，暂未提供环境变量或配置文件开关）。默认（未配置或 `trustedProxy: null`）完全不读取也不信任任何代理头（`X-Forwarded-For`、`X-Forwarded-User`、`Tailscale-User-Login` 等），`Caller.name` 保持 `undefined`。仅在显式配置（非凭据类头名或回调）时启用，遇到重复或逗号折叠头按失败关闭处理，并对结果做清洗（去除控制字符、格式/Bidi 控制符、孤立代理项与换行、去首尾空白、非空校验、上限 128 字符）后写入 `Caller.name`。
