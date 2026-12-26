# paihuo in TypeScript / paihuo 的 TypeScript 版

**English** | [中文](#中文)

This folder is the next version of `paihuo.py`, written step by step. **It is not finished, and `install.sh` leaves it out.** Until it can do everything, `paihuo.py` is the one to use.

It works in the same folder with the same files, so both versions can take turns: what one has written, the other one reads. Never both at once: they share the lock `paihuo.lock`, and the second one ends with an error.

**Stop it before you edit `registry.json`.** This version reads the file only at the start and then writes over it, so a change made meanwhile is lost. `paihuo.py` reads it at every request.

## What it can do now

It opens a folder of paihuo and answers what does not need an agent, in the words of `paihuo.py`:

- `GET /health`, `/targets`, `/sessions`, `/pending`, `/show` (also `extract=result`), and `POST /archive`
- the key, `Origin`, sizes of bodies and wrong requests; see [SPEC.md](../SPEC.md)
- at the start it settles what a stop or a crash has left, and removes old sessions (`PAIHUO_KEEP_DAYS`)

And one thing that `paihuo.py` cannot do:

- `POST /transcript`, the original text of a conversation as a file; see below

## What it cannot do yet

- It starts no agent. `/start`, `/send`, `/stop`, `/wait`, `/mcp` and `/a2a` answer `501`.
- Vibe Island, plugins, other machines (`nodes.json`) and the experimental bridges count as not set up, also if they are.
- It has no command of its own. That of the Python version works with it: `status`, `targets`, `sessions` and `show`. But of a session that is longer than one page, `show` gives only the last page and says that it is still running, also if it is over: it asks `/wait` for that.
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

It needs Node 22.18 or newer, and on Linux the program `flock`, which is part of util-linux. There are no packages to install. Try it with a copy of your folder and another port:

```bash
cp -R ~/.paihuo /tmp/paihuo-copy
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-copy
curl -H "Authorization: Bearer $(cat /tmp/paihuo-copy/api-key.txt)" http://127.0.0.1:18977/sessions
```

Without a folder it uses the one it is called in, and makes the files that are missing. The copy has your key and your sessions: delete it afterwards.

## Test it

```bash
cd ts && node --test 'test/*.test.ts'   # half a minute; needs python3 and the rest of the repository
python3 -m unittest tests.test_ts       # the same from the root, as CI does it, and the vectors
```

- `test/side.test.ts` sends about 900 requests to `paihuo.py` and to this version. Where the answers differ, its list `DIFFERENT` says why. What it does not show is below.
- `test/*_vectors.json` is what `paihuo.py` makes of hard inputs. After a change there, write them again: `python3 ts/test/vectors.py > ts/test/vectors.json`, and the same for `core_vectors` and `http_vectors`.
- `npm run check` checks the types. It needs `typescript` and `@types/node`, which this folder does not bring along yet.

## What is different on purpose

- What `paihuo.py` refuses with a page of HTML is JSON here, like all other errors. Answers are HTTP/1.1, still with one request per connection.
- A request has five minutes to arrive. After that the answer is `408`, and nothing is carried out.
- A `registry.json` that cannot be read is kept as `registry.json.unreadable-<time>`, and stderr says so. If it is a link to a file that is not there, paihuo does not start.
- `NaN` or a number that is too large counts as missing in a config file. So a target with such a `timeout` gets the usual one; `paihuo.py` leaves the target out.
- Of a log only the last 32 MB are read.

## Where things are

`src/main.ts` starts it. `src/ingress/` turns bytes into requests, `src/core/` does the work and knows nothing of HTTP, `src/os/` has what differs between systems, and between Python and JavaScript. Only `node:` modules are used, no packages.

---

## 中文

这个目录是 `paihuo.py` 的下一个版本，一步一步在写。**还没写完，`install.sh` 也不会装它。** 在它什么都能做之前，请继续用 `paihuo.py`。

它用同一个目录、同样的文件，所以两个版本可以轮着用：一个写下的，另一个读得懂。但不能同时运行：两者用同一把锁 `paihuo.lock`，后启动的那个会报错退出。

**改 `registry.json` 之前先停掉它。** 这个版本只在启动时读一次，之后直接覆盖，运行期间手工改的内容会丢。`paihuo.py` 则是每个请求都重新读。

### 现在能做什么

打开一个 paihuo 目录，回答不需要 agent 的请求，用词和 `paihuo.py` 一样：

- `GET /health`、`/targets`、`/sessions`、`/pending`、`/show`（包括 `extract=result`），以及 `POST /archive`
- 密钥、`Origin`、请求体大小、写错的请求，都按 [SPEC.md](../SPEC.md) 处理
- 启动时收拾上次停止或崩溃留下的会话，并清理旧会话（`PAIHUO_KEEP_DAYS`）

还有一件 `paihuo.py` 做不到的事：

- `POST /transcript`：把一段对话的原文写成文件，见下文

### 还不能做什么

- 不会启动任何 agent。`/start`、`/send`、`/stop`、`/wait`、`/mcp`、`/a2a` 一律回答 `501`。
- Vibe Island、插件、其他机器（`nodes.json`）和实验性桥接都算作没有配置，即使配了也一样。
- 没有自己的命令行。Python 版的命令可以配合它用：`status`、`targets`、`sessions` 和 `show`。但会话内容超过一页时，`show` 只给最后一页，还会说它在做，哪怕早就做完了：这一点它要问 `/wait`。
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

需要 Node 22.18 或更新的版本；Linux 上还要有 `flock` 这个程序（util-linux 自带）。不用装任何依赖包。请用目录的副本和另一个端口来试：

```bash
cp -R ~/.paihuo /tmp/paihuo-copy
PAIHUO_PORT=18977 node ts/src/main.ts /tmp/paihuo-copy
curl -H "Authorization: Bearer $(cat /tmp/paihuo-copy/api-key.txt)" http://127.0.0.1:18977/sessions
```

不写目录时就用当前目录，缺的文件会自动建好。副本里有你的密钥和会话，试完请删掉。

### 测试

```bash
cd ts && node --test 'test/*.test.ts'   # 半分钟；需要 python3 和仓库里的其他文件
python3 -m unittest tests.test_ts       # 在仓库根目录跑，和 CI 一样，还会检查对照数据
```

- `test/side.test.ts` 把大约 900 个请求同时发给 `paihuo.py` 和这个版本。回答不一样的地方，原因写在它的 `DIFFERENT` 里；它测不到的写在下面。
- `test/*_vectors.json` 是 `paihuo.py` 对各种难处理的输入给出的结果。改了 `paihuo.py` 之后要重新生成：`python3 ts/test/vectors.py > ts/test/vectors.json`，`core_vectors` 和 `http_vectors` 也一样。
- `npm run check` 检查类型。它需要 `typescript` 和 `@types/node`，这个目录目前还没有带上。

### 有意做得不一样的地方

- `paihuo.py` 用 HTML 页面拒绝的请求，这里和其他错误一样回 JSON。回答用 HTTP/1.1，仍然是一个连接只处理一个请求。
- 一个请求最多用五分钟发完。超时回 `408`，什么都不执行。
- `registry.json` 读不懂时，原文件留作 `registry.json.unreadable-<时间>`，并在 stderr 里说明。如果它是个链接、指向的文件又不在，paihuo 不会启动。
- 配置文件里的 `NaN` 或大得离谱的数字当作没写。所以 `timeout` 写成这样的目标会用默认时限，而 `paihuo.py` 会跳过这个目标。
- 日志只读最后 32 MB。

### 文件在哪里

`src/main.ts` 负责启动。`src/ingress/` 把字节变成请求；`src/core/` 做事，不知道 HTTP；`src/os/` 处理各系统之间、Python 和 JavaScript 之间的不同。只用 `node:` 自带的模块，没有依赖包。
