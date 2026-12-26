# paihuo in TypeScript / paihuo 的 TypeScript 版

**English** | [中文](#中文)

This folder is the next version of `paihuo.py`, written step by step. **It is not finished, and `install.sh` leaves it out.** Until it can do everything, `paihuo.py` is the one to use.

It works in the same folder with the same files, so both versions can take turns: what one has written, the other one reads. Never both at once: they share the lock `paihuo.lock`, and the second one ends with an error.

**Stop it before you edit `registry.json`.** This version reads the file only at the start and then writes over it, so a change made meanwhile is lost. `paihuo.py` reads it at every request.

## What it can do now

It opens a folder of paihuo, hands out tasks to `cli:` targets and answers in the words of `paihuo.py`:

- `POST /start`, `/send` and `/stop` for the commands in `cli-targets.json`, with everything that the README says under "CLI config": conversations that go on, `extract`, `error`, `timeout`, and `folder` with the rules of `PAIHUO_FOLDERS`. Four run at the same time
- `GET /health`, `/targets`, `/sessions`, `/pending`, `/show` (also `extract=result`), and `POST /archive`
- `GET /wait` with `sid`, `sids` or `run`, `summary` and `timeout`
- `POST /mcp` with all tools. What comes later says so, as an error of the tool
- the key, `Origin`, sizes of bodies and wrong requests; see [SPEC.md](../SPEC.md)
- at the start it settles what a stop or a crash has left, and removes old sessions (`PAIHUO_KEEP_DAYS`)
- at its end it ends all commands with everything that they have started. After `kill -9` they go on, and the next paihuo sends nothing to their sessions until they are over

And one thing that `paihuo.py` cannot do:

- `POST /transcript`, the original text of a conversation as a file; see below

## What it cannot do yet

- Only `cli:` targets take tasks. For `acp:` and `a2a:` targets, plugins, other machines and Vibe Island, `/start`, `/send` and `/stop` answer `501`, and so does `/a2a`. In the lists, all but `acp:` and `a2a:` targets count as not set up.
- One call hands out one task. `tasks` may have a single one, because that is what `paihuo run` sends; with more, or with a timeout for a task, the answer is `501`. A fifth command at the same time gets `429` at once and does not wait in line.
- It has no command of its own. That of the Python version works with it: `run` with one target, `wait`, `show`, `send`, `cancel`, `sessions`, `targets` and `status`.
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
- `latest-turn`: only what paihuo itself has, its log of the latest turn. That is so for all targets but Claude Code and Codex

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
cp ~/.paihuo/cli-targets.json /tmp/paihuo-ts/
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-ts
```

Then, in another terminal and also from the root of the repository:

```bash
export PAIHUO_HOME=/tmp/paihuo-ts PAIHUO_PORT=18977
python3 paihuo_cli.py targets
python3 paihuo_cli.py run cli:codex "What is in this folder?"
python3 paihuo_cli.py sessions
```

It makes the files that are missing in its folder, also a key of its own. Without a folder it uses the one it is called in. To see your old sessions in it, copy the whole folder instead, while your paihuo does not run; such a copy has your key too, so delete it afterwards.

## Test it

```bash
cd ts && node --test 'test/*.test.ts'   # less than a minute; needs python3 and the rest of the repository
python3 -m unittest tests.test_ts       # the same from the root, as CI does it, the vectors, and tests of the Python version against this one
# One of these alone:
PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_cli -v
```

- `test/side.test.ts` sends about 1,500 requests to `paihuo.py` and to this version, and `test/side-cli.test.ts` gives both the same tasks for stand-ins of agents: quick, slow, silent, loud, failing and deaf ones. Answers, `registry.json` and logs have to be equal. Where they differ, the lists `DIFFERENT` say why. What they do not show is below.
- `test/*_vectors.json` is what `paihuo.py` makes of hard inputs. After a change there, write them again: `python3 ts/test/vectors.py > ts/test/vectors.json`, and the same for `cli_vectors`, `core_vectors` and `http_vectors`.
- With `PAIHUO_TEST_SERVER`, the tests of `ServerCase` start that server instead of `paihuo.py`; the others still try `paihuo.py`. A test that reaches into the module of `paihuo.py` is skipped and says why ([tests/outside.py](../tests/outside.py)). `tests/test_ts.py` has a list of those that pass; it runs only a few of what `ts/test` compares with `paihuo.py` anyway.
- `npm run check` checks the types. It needs `typescript` and `@types/node`, which this folder does not bring along yet.

## What is different on purpose

- What `paihuo.py` refuses with a page of HTML is JSON here, like all other errors. Answers are HTTP/1.1, still with one request per connection.
- A request has five minutes to arrive. After that the answer is `408`, and nothing is carried out.
- A wait ends when its client leaves. In a list of MCP messages, those after it are not carried out then. A client that only closes its half of the connection still gets its answer. But if that takes longer than half a second, `100 Continue` comes before it, up to two times: only by writing can paihuo tell the two apart. If such a client leaves more than a second later, that is noticed only at the end of its wait.
- Whoever waits for a turn when paihuo ends is told how it has ended. All others who wait get `503` with `paihuo is stopping`; `paihuo.py` cuts them off.
- A `registry.json` that cannot be read is kept as `registry.json.unreadable-<time>`, and stderr says so. If it is a link to a file that is not there, paihuo does not start.
- `NaN` or a number beyond all limits, such as `1e999`, counts as missing, in a config file and in a request. So a target with such a `timeout` gets the usual one; `paihuo.py` leaves the target out.
- Of a log only the last 32 MB are read, so a `RESULT:` line before them is not found. If the last line alone is longer, its first 32 MB are read. The first MB of the log is read too, for the id of the conversation and the preview.
- So JSON that is longer than 32 MB in one piece cannot be read. The turn ends with `FAIL extract`, and if the id of the conversation is nowhere else, the next `/send` gets `410`.
- A conclusion has at most 2,000,000 characters, the first ones. `paihuo.py` keeps a last line of 100 MB as it is, and then every list has it.
- If the disk does not take the begin of a batch, the answer is `500`, as for a single task, and its label stays free. `paihuo.py` answers `200` with a task that has failed.
- The time of a turn begins when it is written down, a moment before its command starts. After a time limit it ends with the command, and not with what the command has started.
- Of `~name/...`, in a config or as a `folder`, only the user's own name is known.
- On a Mac, a `folder` that is named by its number (`/.vol/...`) is always refused: nobody can tell whether it is in paihuo's own folder.
- Node reads variables only as UTF-8. If a value is something else, the agents get U+FFFD in it, and a variable with such a name does not reach them.
- The agents get the limit for open files that Node has raised for itself, not the one that paihuo was started with. Signals that were ignored or blocked when paihuo was started work as usual in them.

## Where things are

`src/main.ts` starts it. `src/ingress/` turns bytes into requests, `src/core/` does the work and knows nothing of HTTP, `src/os/` has what differs between systems, and between Python and JavaScript. Only `node:` modules are used, no packages.

---

## 中文

这个目录是 `paihuo.py` 的下一个版本，一步一步在写。**还没写完，`install.sh` 也不会装它。** 在它什么都能做之前，请继续用 `paihuo.py`。

它用同一个目录、同样的文件，所以两个版本可以轮着用：一个写下的，另一个读得懂。但不能同时运行：两者用同一把锁 `paihuo.lock`，后启动的那个会报错退出。

**改 `registry.json` 之前先停掉它。** 这个版本只在启动时读一次，之后直接覆盖，运行期间手工改的内容会丢。`paihuo.py` 则是每个请求都重新读。

### 现在能做什么

打开一个 paihuo 目录，把任务派给 `cli:` 目标，用词和 `paihuo.py` 一样：

- `POST /start`、`/send`、`/stop`，用于 `cli-targets.json` 里的命令，主 README「CLI 配置」一节写的都支持：接着说、`extract`、`error`、`timeout`，以及 `folder` 和 `PAIHUO_FOLDERS` 的规则。最多同时运行四个
- `GET /health`、`/targets`、`/sessions`、`/pending`、`/show`（包括 `extract=result`），以及 `POST /archive`
- `GET /wait`，可以用 `sid`、`sids` 或 `run`，以及 `summary` 和 `timeout`
- `POST /mcp`，工具都在。还没写好的部分会照实说，算作工具报错
- 密钥、`Origin`、请求体大小、写错的请求，都按 [SPEC.md](../SPEC.md) 处理
- 启动时收拾上次停止或崩溃留下的会话，并清理旧会话（`PAIHUO_KEEP_DAYS`）
- 退出时结束所有命令，连同它们启动的进程。被 `kill -9` 时命令会继续跑，下一个 paihuo 在它们做完之前不会往这些会话里发消息

还有一件 `paihuo.py` 做不到的事：

- `POST /transcript`：把一段对话的原文写成文件，见下文

### 还不能做什么

- 只有 `cli:` 目标能接任务。`acp:` 和 `a2a:` 目标、插件、其他机器和 Vibe Island 的 `/start`、`/send`、`/stop` 回答 `501`，`/a2a` 也是。在各个列表里，除了 `acp:` 和 `a2a:` 目标，其他几种都算作没有配置。
- 一次只能派一个任务。`tasks` 里可以有一个，因为 `paihuo run` 就是这样发的；多于一个，或者给单个任务写了时限，回答是 `501`。同时跑的命令已有四个时，第五个马上得到 `429`，不会排队。
- 没有自己的命令行。Python 版的命令可以配合它用：`run`（一次一个目标）、`wait`、`show`、`send`、`cancel`、`sessions`、`targets` 和 `status`。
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
- `latest-turn`：只有 paihuo 自己手里的，也就是最近一轮的日志。除了 Claude Code 和 Codex，其他目标目前都是这样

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
cp ~/.paihuo/cli-targets.json /tmp/paihuo-ts/
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-ts
```

然后在另一个终端里，同样在仓库根目录：

```bash
export PAIHUO_HOME=/tmp/paihuo-ts PAIHUO_PORT=18977
python3 paihuo_cli.py targets
python3 paihuo_cli.py run cli:codex "这个目录里有什么？"
python3 paihuo_cli.py sessions
```

它会在自己的目录里建好缺的文件，包括一把自己的密钥。不写目录时就用当前目录。想在里面看到旧会话，就在你的 paihuo 停着的时候复制整个目录；这样的副本里也有你的密钥，试完请删掉。

### 测试

```bash
cd ts && node --test 'test/*.test.ts'   # 不到一分钟；需要 python3 和仓库里的其他文件
python3 -m unittest tests.test_ts       # 在仓库根目录跑，和 CI 一样，还会检查对照数据，并用 Python 版的测试来测这个版本
# 只跑其中一个：
PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_cli -v
```

- `test/side.test.ts` 把大约 1500 个请求同时发给 `paihuo.py` 和这个版本；`test/side-cli.test.ts` 让两边把同样的任务派给各种假 agent：快的、慢的、不出声的、话特别多的、失败的、叫不停的。回答、`registry.json` 和日志都必须一样。不一样的地方，原因写在各自的 `DIFFERENT` 里；它们测不到的写在下面。
- `test/*_vectors.json` 是 `paihuo.py` 对各种难处理的输入给出的结果。改了 `paihuo.py` 之后要重新生成：`python3 ts/test/vectors.py > ts/test/vectors.json`，`cli_vectors`、`core_vectors` 和 `http_vectors` 也一样。
- 设了 `PAIHUO_TEST_SERVER`，基于 `ServerCase` 的测试就会启动那个服务，而不是 `paihuo.py`；其他测试测的仍然是 `paihuo.py`。要用到 `paihuo.py` 模块内部的测试会跳过，并说明原因（见 [tests/outside.py](../tests/outside.py)）。`tests/test_ts.py` 里列了一批能通过的；`ts/test` 本来就在和 `paihuo.py` 对照的内容，那里只留了几个。
- `npm run check` 检查类型。它需要 `typescript` 和 `@types/node`，这个目录目前还没有带上。

### 有意做得不一样的地方

- `paihuo.py` 用 HTML 页面拒绝的请求，这里和其他错误一样回 JSON。回答用 HTTP/1.1，仍然是一个连接只处理一个请求。
- 一个请求最多用五分钟发完。超时回 `408`，什么都不执行。
- 客户端走了，它的等待就结束；如果是一组 MCP 消息，排在后面的也不再执行。只关掉自己那一半连接的客户端照样会收到回答，但如果要等半秒以上，前面会先来最多两次 `100 Continue`：不写点东西，paihuo 分不清这两种情况。这样的客户端如果一秒多以后才走，要到等待结束时才会发现。
- paihuo 退出时，等某一轮的客户端会得知它是怎么结束的；其他还在等的会收到 `503` 和 `paihuo is stopping`。`paihuo.py` 会直接断开。
- `registry.json` 读不懂时，原文件留作 `registry.json.unreadable-<时间>`，并在 stderr 里说明。如果它是个链接、指向的文件又不在，paihuo 不会启动。
- 配置文件和请求里的 `NaN`，以及 `1e999` 这种大得离谱的数字，都当作没写。所以 `timeout` 写成这样的目标会用默认时限，而 `paihuo.py` 会跳过这个目标。
- 日志只读最后 32 MB，更早的 `RESULT:` 行找不到。如果光是最后一行就超过这个长度，读的是这一行开头的 32 MB。另外会读日志开头的 1 MB，用来找对话的编号和预览。
- 所以一整段超过 32 MB 的 JSON 读不了：这一轮以 `FAIL extract` 结束；如果对话的编号别处都没有，下一次 `/send` 会得到 `410`。
- 结论最多 2,000,000 个字符，取开头的部分。`paihuo.py` 会把 100 MB 的最后一行原样留下，之后每个列表里都有它。
- 磁盘写不进一批任务的开头时，回答是 `500`，和单个任务一样，标签也还能再用。`paihuo.py` 会回 `200`，里面的任务标为失败。
- 一轮的耗时从记下它的那一刻算起，比命令启动早一点点。超时的时候算到命令本身结束为止，不算它启动的其他进程。
- 配置里或者 `folder` 写的 `~名字/...`，只认当前用户自己的名字。
- 在 Mac 上，用编号写的 `folder`（`/.vol/...`）一律拒绝：没法判断它是不是在 paihuo 自己的目录里。
- Node 只按 UTF-8 读环境变量。值不是 UTF-8 时，agent 拿到的里面会有 U+FFFD；名字不是 UTF-8 的变量，agent 拿不到。
- agent 能同时打开多少文件，用的是 Node 给自己调高后的上限，不是启动 paihuo 时的那个。启动 paihuo 时被忽略或屏蔽的信号，在 agent 里恢复正常。

### 文件在哪里

`src/main.ts` 负责启动。`src/ingress/` 把字节变成请求；`src/core/` 做事，不知道 HTTP；`src/os/` 处理各系统之间、Python 和 JavaScript 之间的不同。只用 `node:` 自带的模块，没有依赖包。
