# 写一个插件 / Writing a plugin

中文在前，英文在后，内容相同。怎么安装和启用插件，见 [README](../README.md#插件--plugins)。

Chinese first, then [English](#english), with the same content. How to install and enable a plugin is in the [README](../README.md#插件--plugins).

---

## 中文

插件让 paihuo 在无头协议层上扩展新的目标适配器，不用改 `paihuo.py`。它是一个文件夹，里面有一份清单 `plugin.json` 和一个程序。程序用什么语言写都行：paihuo 启动它，往它的 stdin 写一行行 JSON，从它的 stdout 读一行行 JSON。这套消息就是 ACP（[Agent Client Protocol](https://agentclientprotocol.com)）第 1 版的一小部分，这里都写全了，不用另外查。

装好之后，目标叫 `<插件名>:<目标>`，例如 `echo:plain`。`/start`、`/wait`、`/show`、`/send`、`/stop`、`/archive`、MCP 和多台机器都能用它。

### 从示例开始

[`examples/plugin-echo`](../examples/plugin-echo) 是可以照抄的最小插件，只用 Python 标准库。复制一份，改掉名字，每改一步都检查一次：

```bash
cp -R examples/plugin-echo ~/my-plugin
python3 paihuo.py --check-plugin ~/my-plugin --prompt "hello"
```

想看一个真正能用的，有 [`examples/webhook`](../examples/webhook)：它把任务发给一个网址，有自己的设置和密钥文件，会请求权限，等待时能取消。

### 清单 plugin.json

下面写出了所有字段，示例只用了其中一部分：

```json
{
  "api": 1,
  "name": "echo",
  "version": "0.1.0",
  "about": "Sends back what it is told",
  "cmd": "python3",
  "args": ["echo.py"],
  "targets": ["plain", "loud"],
  "accepts": ["folder", "model", "effort"],
  "accepts_on_send": ["model"],
  "models": [{"id": "big", "label": "The big one"}, {"id": "small"}],
  "efforts": [{"id": "low"}, {"id": "high"}],
  "multi_turn": true,
  "concurrent": 1,
  "env": ["ECHO_TOKEN"],
  "files": true,
  "tier": "standard"
}
```

| 字段 | 必填 | 写什么 |
| --- | --- | --- |
| `api` | 是 | 数字 `1`，这份文档的版本。以后不兼容时会加一；对不上的插件不会加载 |
| `name` | 是 | 1 到 32 个小写字母、数字或 `-`，以字母开头。装好后文件夹必须同名。不能用 `acp`、`cli`、`a2a`、`island`、`paihuo` |
| `version` | 是 | 你的版本号，最多 40 个字符。会记在用这个插件的会话里 |
| `about` | 否 | 一句话说明，给人看。只有 `--check-plugin` 会显示它 |
| `cmd` | 是 | 要启动的程序。直接启动，不经过 shell |
| `args` | 否 | 参数，字符串列表 |
| `targets` | 是 | 一个或多个目标名，不能重复。每个 1 到 64 个字母、数字或 `.` `_` `-`，以字母或数字开头 |
| `accepts` | 否 | `/start` 的可选字段里，你用得上哪些：`folder`、`model`、`effort`。不写就是都不用。用户给了你不用的字段，paihuo 不转给你，并在响应的 `ignored` 里列出来 |
| `accepts_on_send` | 否 | `accepts` 里的 `model`、`effort`，哪些在对话中途也能换。用户在 `/send` 里给了，你在那一轮的 `session/prompt` 里收到，见下文。不写就是都不能换，用户给了会列在 `/send` 响应的 `ignored` 里 |
| `models` | 否 | 用户可以选的 `model`，每个是 `{"id": "…", "label": "…"}`：`id` 最多 40 个字符，`label` 是给人看的说明，可以不写。`/targets` 会在你的每个目标那一行原样列出。paihuo 不拿它检查任务：用户给了别的值，由你来拒绝 |
| `efforts` | 否 | 用户可以选的 `effort`，写法和 `models` 一样 |
| `multi_turn` | 否 | 默认 `true`：一轮结束后还能用 `/send` 接着说。写 `false` 时，第一轮结束会话就结束，也不能再打开 |
| `concurrent` | 否 | 这个插件最多同时有几个会话，从 1 起。多出来的 `/start` 返回 429。等着 `/send` 的空闲会话也算，能重新打开的除外：它会让出名额。不写就只受总数限制：ACP 和插件的会话加起来最多 4 个 |
| `env` | 否 | 你需要的环境变量的名字，见下文「环境」 |
| `files` | 否 | 写 `true` 时，你可以返回文件，见下文「返回文件」 |
| `tier` | 否 | `standard`（默认）或 `experimental`。靠别人的界面工作、随时可能失效的，写 `experimental`：`/targets` 里会标出来、排在后面，用户还可以用环境变量 `PAIHUO_EXPERIMENTAL` 关掉它 |

- `cmd` 和 `args` 里，含 `/`、以 `.` 或 `~` 开头，或以 `.py` `.js` `.mjs` `.cjs` `.sh` 结尾的值算路径，相对于插件的文件夹；`~` 是用户目录。以 `@` 开头的值不算路径，例如 `@scope/pkg`。`--config=./x.json` 含 `/`，会被当成一个路径，请拆成两个参数。网址也一样，所以请写在程序里。其他值原样传给程序，例如 `python3`、`-u`，只去掉前后的空格。
- 可选字段写 `null` 等于没写。不认识的字段会被忽略。

### 一次会话里的消息

每个会话 paihuo 启动一个进程，会话结束时结束它。所以你的程序只管一个会话；同时有几个会话，就有几个进程。

规则：

- 一条消息占一行，UTF-8，以换行结尾，中间不能有换行。写完立即 flush，否则 paihuo 收不到。
- stdout 只放消息。不是 JSON 对象的行会被跳过。给人看的内容写到 stderr。
- 直接使用已经打开的 stdin、stdout 和 stderr，不要按路径打开 `/dev/stdin`、`/dev/stdout` 或 `/dev/stderr`：它们可能是 socket，这样在 Linux 上打不开。shell 脚本里写 `>&2`，不要写 `> /dev/stderr`。
- 带 `id` 的是请求，必须回答，回答里的 `id` 照抄。不带 `id` 的是通知，不要回答。

下面是和示例的一次完整会话，任务是 `{"target": "echo:plain", "model": "big", "text": "Hello"}`。`→` 是 paihuo 发给插件的，`←` 是插件发给 paihuo 的。

```text
→ {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": false, "writeTextFile": false}, "terminal": false}, "clientInfo": {"name": "paihuo", "version": "0.1.0"}}}
← {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}}
→ {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": "/Users/me/paihuo/workspace", "mcpServers": [], "_meta": {"paihuo": {"target": "plain", "permission": "work", "model": "big"}}}}
← {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "echo-1"}}
→ {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": "echo-1", "prompt": [{"type": "text", "text": "Hello"}]}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "(big), "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "turn "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "1: "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\nRESULT: words sent back: 1\n"}}}}
← {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}}
```

一步一步看：

1. `initialize`：回答 `protocolVersion` 是 `1`。
2. `session/new`：`_meta.paihuo.target` 是用户选的目标，`permission` 是用户给这个插件的权限，见下文「权限」。`model` 和 `effort` 只在你声明了 `accepts`、用户又给了的时候才有。`cwd` 是工作目录，进程也在那里启动：你声明了 `folder`、用户又选了目录时，就是那个目录，否则是 paihuo 的 `workspace/`。`mcpServers` 总是空的。回答一个 `sessionId`，内容随意，之后的消息都会带着它。
3. `session/prompt`：一轮任务。文字在 `prompt` 里，总是一段 `text`。用户用 `/send` 换了 `accepts_on_send` 里的选项时，这里也有 `_meta.paihuo`，只含换了的，例如 `{"model": "small"}`；从这一轮起都用它。之后的 `session/resume` 给的也是它；为了这次 `/send` 才重新打开的那一次也一样。
4. `session/update`：把回答一段一段发出去，每段一条 `agent_message_chunk`。paihuo 把各段原样接起来，运行中 `/show` 就能看到，所以有一点发一点。换行要自己写；只有在工具调用（见下文）之后，下一段会自动另起一行。一轮只保留前 2 MB，后面的会丢失，包括 `RESULT:` 行。
5. 最后回答 `session/prompt`，这一轮就结束了。之后再发的文字不会影响结论。

用户 `/send` 时，会再来一条 `session/prompt`，`sessionId` 相同，`id` 不同。前一轮没结束，不会来下一轮。

前两步每步要在 30 秒内回答，否则启动失败，用户得到 502。不能干活时（例如应用没装、没登录），用错误回答 `session/new`。用户在 502 的 `stderr` 里看到 `acp error -32000: <你的 message>`：

```json
{"jsonrpc": "2.0", "id": 2, "error": {"code": -32000, "message": "The app is not signed in. Open it, sign in and try again."}}
```

### 一轮怎么结束

| 你做的 | 用户看到的 |
| --- | --- |
| 回答 `{"stopReason": "end_turn"}` | 正常结束。状态是 `waiting_for_input`；`multi_turn` 是 `false` 时是 `done` |
| 回答 `refusal`、`max_tokens` 或 `max_turn_requests` | 同上，但没有 `RESULT:` 行时，结论是 `FAIL <原因>` |
| 用错误回答：`"error": {"code": -32603, "message": "…"}` | `failed`，结论是 `FAIL acp error <code>: <你的 message>`。`multi_turn` 是 `true` 时会话还在，可以再 `/send` |
| 进程中途退出 | `failed`，结论里有退出码和 stderr 的最后一段。会话结束 |

`cancelled` 只在收到 `session/cancel` 之后用，见下文。

### RESULT: 行

`/wait` 之后，用户通常只取结论：回答里最后一个以 `RESULT:` 开头的行，后面是一句话。没做成时写 `RESULT: FAIL <原因>`。它必须单独成行，所以先发一个换行。

`/start` 带 `"report": true` 时，paihuo 会在任务文字末尾加一句话，要求对方用这样一行收尾。你把任务转给一个能听懂的 agent 时，它自己会写；你的程序自己产生回答时，由程序来写。没有这一行也不算错，只是 `found` 为 `false`，用户要看全文。

### 返回文件（可选）

回答里有文件时，例如下载的图片，在清单里写 `"files": true`。这样每个会话都有自己的文件夹，`session/new` 和 `session/resume` 的 `_meta.paihuo.files` 是它的绝对路径。把文件写进去，写完再发一条 `agent_message_chunk`，内容是 `resource_link`：

```json
{"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "resource_link", "name": "my cat.png", "uri": "file:///Users/me/paihuo/logs/files/acp-1/my%20cat.png"}}}}
```

用户在 `/show` 的 `files` 里看到这一轮所有文件的绝对路径，`extract=result` 和 MCP 的 `show` 也一样。

- `uri` 以 `file://` 开头，后面是绝对路径，按 UTF-8 写成百分号编码：除了空格和非 ASCII 字符，`%`、`#` 和 `?` 也要编码，否则文件不收，或者认成另一个。在 Python 里用 `pathlib.Path(path).as_uri()`。文件名里不能有换行等控制字符。`name` 必须有，paihuo 目前不用它。
- 只收这个文件夹里已经存在的普通文件，子文件夹里的也可以。别处的文件、指向别处的链接都不收：不会出现在 `files` 里，paihuo 在自己的 stderr 里写一行，这一轮照常进行。
- 一轮最多 20 个；所有路径写成 JSON，一共最多 5000 个字符。下一轮从空的开始，以前的文件留在原处。
- 要在回答 `session/prompt` 之前发。也发一点文字，用户才知道文件是什么。
- 文件夹和会话的日志一起删除。paihuo 只在你返回文件时看它在不在这个文件夹里，不打开、不检查内容、也不复制；在别的机器上做的任务，路径是那台机器上的。
- 文件夹里也可以放你自己的数据，例如接着说所需要的。

### 等待、超时和取消

- **沉默。** 一轮中 stdout 120 秒没有任何输出（stderr 不算），paihuo 就认为它卡住了：这一轮失败，会话结束。要等很久时，先报告一个工具调用，做完再报告完成；中间不受这条限制。用户目前看不到 `title`：

  ```json
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "tool_call", "toolCallId": "wait-1", "title": "Waiting for the app", "status": "in_progress"}}}
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "wait-1", "status": "completed"}}}
  ```

- **时间上限。** 一轮默认最多 600 秒，用户可以在 `plugins.json` 里用 `timeout` 改。到时间后 paihuo 像下面这样取消，这一轮失败，会话结束。
- **取消。** 用户 `/stop` 或 `/archive`、沉默超过 120 秒、到了时间上限，或 paihuo 要停止时，如果一轮还在进行，你会收到通知：

  ```json
  {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "echo-1"}}
  ```

  停下手里的事，然后用 `{"stopReason": "cancelled"}` 回答还没回答的 `session/prompt`。你有 3 秒。所以干活的时候也要继续读 stdin，例如把活放在另一个线程里。
- **结束。** 然后 paihuo 给你的进程和它启动的子进程发 SIGTERM，2 秒后还在就发 SIGKILL。空闲的会话被 `/stop`、`/archive`，或空闲满 15 分钟时，直接到这一步，没有 `session/cancel`。`multi_turn` 是 `false` 时，你一回答 `session/prompt` 就到这一步，所以收尾要在回答之前做完。
- **stdin 关闭。** paihuo 意外退出时只有这个信号。读到 stdin 结束时，先结束你启动的程序，再退出；这时没有别人来结束它们，也没有别人来结束你的进程。

### 权限

用户在 `plugins.json` 里决定 `permission`：`work` 或 `readonly`。动手改东西（写文件、发消息、花钱）之前，发这样的请求，等到回答再继续：

```json
{"jsonrpc": "2.0", "id": "ask-1", "method": "session/request_permission", "params": {"sessionId": "echo-1", "toolCall": {"toolCallId": "write-1", "title": "Write notes.txt"}, "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"}, {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}}
```

paihuo 马上回答，不会去问用户。`work` 选 `allow_once` 或 `allow_always` 的那一项，`readonly` 选 `reject_once` 或 `reject_always` 的那一项：

```json
{"jsonrpc": "2.0", "id": "ask-1", "result": {"outcome": {"outcome": "selected", "optionId": "yes"}}}
```

没有合适的选项，或这一轮正在取消时，回答是 `{"outcome": {"outcome": "cancelled"}}`，等于不允许。你发的其他请求（例如 `fs/read_text_file`）得到错误 `-32601`：paihuo 不提供，请自己读写文件。

`session/new` 和 `session/resume` 的 `_meta.paihuo.permission` 也说是哪一个。没法一步一步请求时用它，例如你操作的应用会自己动手：`readonly` 时，它一开始做不该做的事就让它停下，并用错误说清楚怎样允许。以前的 paihuo 没有这个字段，那时当作 `readonly`。

### 环境

进程只得到这些环境变量，而且只有设置过的才有：

- `PATH`、`HOME`、`USER`、`LOGNAME`、`SHELL`、`LANG`、所有 `LC_*`、`TMPDIR`、`TZ`
- Linux 上操作桌面应用要用的：`DISPLAY`、`WAYLAND_DISPLAY`、`XAUTHORITY`、`XDG_RUNTIME_DIR`、`DBUS_SESSION_BUS_ADDRESS`
- 你在 `env` 里写了名字的

代理设置（例如 `HTTPS_PROXY`）也要写进 `env` 才有。`a2a-targets.json` 和 `nodes.json` 的 `token_env` 用到的变量，以及 `PAIHUO_` 开头的变量，写了也不会给。在你的说明里告诉用户：要设置哪些变量，它们要设在启动 paihuo 的环境里。没设置时用一句话说清楚，不要崩溃。

密钥最好从文件里读，例如 `~/.config/<你的插件>/token`（权限 0600），不要放进环境变量：用户很可能得把变量写进服务的配置文件。

这不是沙箱。你的程序以用户的身份运行，能读写用户的文件。用户信任你，请只做说明里写的事。

### stderr 和文件

- stderr 存进用户的 `logs/<sid>.stderr.log`，每个会话最多 2 MB。进程意外退出时，最后 2000 字节会出现在错误信息里。不要把密钥写进去。
- 插件的文件夹更新时会被整个换掉。要保存的东西放到别处，例如 `~/.config/<你的插件>/`。
- 工作目录不是插件的文件夹。要读自己文件夹里的文件，从程序自身的位置算路径，或在 `args` 里写 `./文件名`。

### 检查

```bash
python3 paihuo.py --check-plugin <文件夹> --target <目标> --prompt "一句话"
```

不用启用，不用启动 paihuo，也不会留下记录。它检查清单，把问题一次列全，然后在临时文件夹里启动插件，做 `initialize` 和 `session/new`，打印收到的回答。带 `--prompt` 时再做一轮：打印文字、`RESULT:` 行、怎么结束的。返回的文件会列成 `ok    file: …`，不收的是 `FAIL`。最后告诉插件停下，看进程有没有退出。`--target` 只写目标名，例如 `plain`，不是 `echo:plain`；不写就用第一个目标。

- `ok` 正常，`note` 供参考，`FAIL` 要改。有 `FAIL` 时退出码是 1，否则是 0。
- 用的是 paihuo 自己的代码，超时和沉默的规则也一样。`permission` 是 `readonly`，权限请求也这样回答。
- `env` 里没设置的变量会列出名字；输出里出现已声明变量的值时，会换成 `[token]`；短于 4 个字符的值除外。
- 检查不会试这些：得到允许之后的动作、`folder` / `model` / `effort`、第二轮、取消。请启用后用 `work` 试一遍，包括 `/send` 和 `/stop`。
- 给写插件的 AI Agent 看 [CONTRIBUTING_AGENT.md](../CONTRIBUTING_AGENT.md)（边界：不改内核、不读密钥、结论行 `RESULT:`、`permission` 两档、回环）。CI 跑 `tests/test_plugin_contract.py`：

```bash
python3 -m unittest tests.test_plugin_contract -v
```

### 会话结束之后接着说（可选）

会话因为空闲、`/stop`、超时、崩溃或 paihuo 重启结束之后，用户的 `/send` 默认返回 410。你的程序自己保存对话、能再打开它时，在 `initialize` 的回答里说出来，如下面第一行。之后 `/send` 会启动一个新进程，第二步不发 `session/new`，改发第二行这样的请求。打开之后回答 `{}`，接着就是 `session/prompt`：

```json
{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {"sessionCapabilities": {"resume": {}}}}}
{"jsonrpc": "2.0", "id": 2, "method": "session/resume", "params": {"cwd": "/Users/me/paihuo/workspace", "mcpServers": [], "_meta": {"paihuo": {"target": "plain", "permission": "work", "model": "big"}}, "sessionId": "echo-1"}}
```

- `"sessionCapabilities": {"resume": {}}` 对应 `session/resume`，`"loadSession": true` 对应 `session/load`。做一个就行；两个都报时，paihuo 用 `session/resume`，它回答 `-32601` 才换 `session/load`。
- 按 ACP 的规定，`session/load` 要先把整段对话用 `session/update` 重发一遍再回答，`session/resume` 不发。paihuo 在发出下一条 `session/prompt` 之前，不记录你发的任何 `session/update`，这时的权限请求一律回答 `cancelled`。你回答之后，要等你 0.3 秒没有输出，它才发。
- `sessionId` 是你在 `session/new` 里给的那个，所以每段对话要用不同的编号；示例里固定的 `echo-1` 不行。`cwd` 和 `_meta` 也和开始时一样，除非你的清单已经不再接受 `model` 或 `effort`，或者用户用 `/send` 换过它们，那时给的是最后的值；`permission` 是用户现在给的。
- 没有这段对话了，用 `-32002` 的错误回答，用户得到 410；`-32601` 和 `-32602` 也一样。其他错误是 502，你的话在 `stderr` 里，用户可以再试。打开要在 45 秒内完成。
- 被中断的那一轮不会重来。下一条消息来的时候，对话要停在一个能接着说的地方。
- 每次收到消息就存盘，不要等到退出时：进程可能被直接结束。

### 操作桌面应用时

有些应用（例如豆包）没有接口，只能打开窗口、输入、等回答。这样的插件建议：

- [ ] 一问一答：`"multi_turn": false`。每个任务都从新对话开始，不接着用户自己的对话
- [ ] 一次一个：`"concurrent": 1`，几个任务不会抢同一个窗口
- [ ] 应用没装、没打开、没登录，或找不到输入框时，用错误回答 `session/new` 或 `session/prompt`，说清楚用户该做什么。不要一直等
- [ ] 等应用回答时，发 `tool_call`，否则 120 秒后算失败。回答出来一点就发一点
- [ ] 确认回答已经写完再结束这一轮，例如停止按钮消失、文字不再变化
- [ ] 收到 `session/cancel`，在应用里也点停止
- [ ] 自己写 `RESULT:` 行，或把任务原样交给应用，让它来写
- [ ] 关掉你打开的窗口之后，再回答 `session/prompt`
- [ ] 不读应用保存的登录信息。用到调试端口时，只连本机
- [ ] 在说明里写清楚：任务文字会发给这个应用；macOS 上要在「系统设置 → 隐私与安全性 → 辅助功能」里允许哪个程序；会不会移动鼠标、占用键盘

### 发布

把文件夹放到任何地方都行，例如一个 git 仓库。用户自己复制到 `plugins/<插件名>/`，更新时换掉整个文件夹；paihuo 不下载，也不自动更新。改了行为就改 `version`。

---

## English

A plugin extends paihuo's headless protocol layer with a new target adapter without modifying `paihuo.py`. It is a folder with a manifest, `plugin.json`, and a program. Any language will do: paihuo starts the program, writes lines of JSON to its stdin and reads lines of JSON from its stdout. The messages are a small part of version 1 of ACP, the [Agent Client Protocol](https://agentclientprotocol.com). All you need of it is on this page.

Once installed, a target is called `<plugin>:<target>`, such as `echo:plain`. `/start`, `/wait`, `/show`, `/send`, `/stop`, `/archive`, MCP and several machines all work with it.

### Start from the example

[`examples/plugin-echo`](../examples/plugin-echo) is the smallest plugin worth copying. It uses only the Python standard library. Copy it, change the name, and check it after every step:

```bash
cp -R examples/plugin-echo ~/my-plugin
python3 paihuo.py --check-plugin ~/my-plugin --prompt "hello"
```

For one that does real work, see [`examples/webhook`](../examples/webhook): it sends a task to a web address, has settings and files with keys of its own, asks for a permission, and can be cancelled while it waits.

### The manifest, plugin.json

This one shows every field; the example uses only some of them:

```json
{
  "api": 1,
  "name": "echo",
  "version": "0.1.0",
  "about": "Sends back what it is told",
  "cmd": "python3",
  "args": ["echo.py"],
  "targets": ["plain", "loud"],
  "accepts": ["folder", "model", "effort"],
  "accepts_on_send": ["model"],
  "models": [{"id": "big", "label": "The big one"}, {"id": "small"}],
  "efforts": [{"id": "low"}, {"id": "high"}],
  "multi_turn": true,
  "concurrent": 1,
  "env": ["ECHO_TOKEN"],
  "files": true,
  "tier": "standard"
}
```

| Field | Required | What to write |
| --- | --- | --- |
| `api` | yes | The number `1`, the version of this page. It goes up when something incompatible changes; a plugin with another number is not loaded |
| `name` | yes | 1 to 32 lower-case letters, digits or `-`, with a letter first. The installed folder must have the same name. Not allowed: `acp`, `cli`, `a2a`, `island`, `paihuo` |
| `version` | yes | Your version, at most 40 characters. It is noted in every session with the plugin |
| `about` | no | One line for people. Only `--check-plugin` shows it |
| `cmd` | yes | The program to start. It is started directly, without a shell |
| `args` | no | Its arguments, a list of strings |
| `targets` | yes | One or more names of targets, all different. Each has 1 to 64 letters, digits or `.` `_` `-`, with a letter or a digit first |
| `accepts` | no | Which optional fields of `/start` you use: `folder`, `model`, `effort`. Without it, none. If a task has one that you do not use, you are not told, and the response lists it in `ignored` |
| `accepts_on_send` | no | Which of `model` and `effort` in `accepts` can also change in the middle of a conversation. If the user gives one with `/send`, you get it in `session/prompt` of that turn, see below. Left out, none can: what the user gives is listed in `ignored` of the answer to `/send` |
| `models` | no | What the user can choose as `model`, each as `{"id": "…", "label": "…"}`: an `id` of at most 40 characters, and a `label` for people, which may be left out. `/targets` lists them as they are in the row of each of your targets. paihuo does not check a task against them: if the user gives something else, it is up to you to refuse it |
| `efforts` | no | What the user can choose as `effort`, written like `models` |
| `multi_turn` | no | `true` by default: after a turn, `/send` can continue. With `false`, the session ends with its first turn and cannot be opened again |
| `concurrent` | no | How many sessions of this plugin there may be at a time, from 1. One more `/start` is a 429. An idle session that waits for `/send` counts too, unless it can be opened again: then it gives way. Without it only the general limit holds: 4 sessions of ACP targets and plugins together |
| `env` | no | The names of the environment variables you need, see "Environment" below |
| `files` | no | With `true` you can hand back files, see "Handing back files" below |
| `tier` | no | `standard` (the default) or `experimental`. Write `experimental` if you depend on somebody else's window or page and may break at any time: `/targets` says so and lists you later, and the user can switch you off with the environment variable `PAIHUO_EXPERIMENTAL` |

- In `cmd` and `args`, a value that contains `/`, begins with `.` or `~`, or ends in `.py` `.js` `.mjs` `.cjs` `.sh` is a path, relative to the folder of the plugin. `~` is the home directory. A value that begins with `@`, such as `@scope/pkg`, is no path. `--config=./x.json` contains `/` and would be taken for one path, so write two arguments. The same goes for a URL, so keep it in your program. Anything else is passed on as it is, such as `python3` or `-u`, but without spaces around it.
- An optional field that is `null` counts as left out. Unknown fields are ignored.

### The messages of a session

paihuo starts one process for every session and ends it with the session. So your program looks after one session only; if there are several at a time, there are several processes.

The rules:

- One message is one line of UTF-8 that ends with a newline and has none inside. Flush after every message, or paihuo does not get it.
- Only messages go to stdout. A line that is not a JSON object is skipped. Write what is meant for people to stderr.
- Use stdin, stdout and stderr as they are open already. Do not open `/dev/stdin`, `/dev/stdout` or `/dev/stderr` by path: they may be sockets, and then that fails on Linux. In a shell script, write `>&2` and not `> /dev/stderr`.
- A message with an `id` is a request. It must be answered, with the same `id`. One without an `id` is a notification: do not answer it.

Here is a complete session with the example, for the task `{"target": "echo:plain", "model": "big", "text": "Hello"}`. `→` goes from paihuo to the plugin, `←` from the plugin to paihuo.

```text
→ {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": false, "writeTextFile": false}, "terminal": false}, "clientInfo": {"name": "paihuo", "version": "0.1.0"}}}
← {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}}
→ {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": "/Users/me/paihuo/workspace", "mcpServers": [], "_meta": {"paihuo": {"target": "plain", "permission": "work", "model": "big"}}}}
← {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "echo-1"}}
→ {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": "echo-1", "prompt": [{"type": "text", "text": "Hello"}]}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "(big), "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "turn "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "1: "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello "}}}}
← {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\nRESULT: words sent back: 1\n"}}}}
← {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}}
```

Step by step:

1. `initialize`: answer that `protocolVersion` is `1`.
2. `session/new`: `_meta.paihuo.target` is the target that the user chose, and `permission` is what the user allows your plugin, see "Permissions" below. `model` and `effort` are there only if you list them in `accepts` and the task has them. `cwd` is the working directory, and the process is started in it: the directory that the user chose, if you accept `folder` and there is one, else the `workspace/` of paihuo. `mcpServers` is always empty. Answer with a `sessionId` of your choice; all later messages carry it.
3. `session/prompt`: one turn. The task is in `prompt`, always as one piece of `text`. If the user changes an option of `accepts_on_send` with `/send`, there is a `_meta.paihuo` here too, with only what has changed, such as `{"model": "small"}`. It counts from this turn on. A later `session/resume` has it, too, and so has the one that opens the session again for this very `/send`.
4. `session/update`: send the answer piece by piece, each in an `agent_message_chunk`. paihuo joins the pieces as they are, and `/show` has them while the turn runs, so send what you have. Write the line breaks yourself; only after a tool call (see below) does the next piece begin on a new line by itself. Only the first 2 MB of one turn are kept; the rest is lost, a `RESULT:` line included.
5. Answer `session/prompt` at the end, and the turn is over. Text that comes later does not change its result.

With `/send`, another `session/prompt` comes, with the same `sessionId` and another `id`. It never comes before the last turn is over.

Each of the first two steps has to be answered within 30 seconds. Otherwise the start fails, and the user gets a 502. If you cannot work, for example because the app is not installed or not signed in, answer `session/new` with an error. The user finds `acp error -32000: <your message>` in the `stderr` of the 502:

```json
{"jsonrpc": "2.0", "id": 2, "error": {"code": -32000, "message": "The app is not signed in. Open it, sign in and try again."}}
```

### How a turn ends

| What you do | What the user sees |
| --- | --- |
| Answer `{"stopReason": "end_turn"}` | A normal end. The state is `waiting_for_input`, or `done` if `multi_turn` is `false` |
| Answer `refusal`, `max_tokens` or `max_turn_requests` | The same, but without a `RESULT:` line the result is `FAIL <reason>` |
| Answer with an error: `"error": {"code": -32603, "message": "…"}` | `failed`; the result is `FAIL acp error <code>: <your message>`. If `multi_turn` is `true`, the session is still there for another `/send` |
| The process exits in the middle | `failed`; the result has the exit code and the end of stderr. The session is over |

Use `cancelled` only after a `session/cancel`, see below.

### The RESULT: line

After `/wait`, users mostly read only the result: the last line of the answer that begins with `RESULT:`, followed by one sentence. If the task did not work out, write `RESULT: FAIL <reason>`. It has to be a line of its own, so send a line break before it.

If `/start` has `"report": true`, paihuo adds a sentence to the end of the task that asks for such a line. If you pass the task on to an agent that understands it, the agent writes the line; if your program makes the answer itself, the program has to. An answer without the line is not an error, but then `found` is `false`, and the user has to read the whole text.

### Handing back files (optional)

If your answer has files, such as pictures that you have downloaded, write `"files": true` in the manifest. Every session then has a folder of its own; `_meta.paihuo.files` in `session/new` and `session/resume` is its absolute path. Write the file there, and when it is complete, send an `agent_message_chunk` with a `resource_link`:

```json
{"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "resource_link", "name": "my cat.png", "uri": "file:///Users/me/paihuo/logs/files/acp-1/my%20cat.png"}}}}
```

The user finds the absolute paths of all files of the turn in `files` of `/show`, also with `extract=result` and in `show` of MCP.

- `uri` begins with `file://`, followed by the absolute path, percent-encoded as UTF-8: not only spaces and characters outside ASCII, but also `%`, `#` and `?`. Otherwise the file is not taken, or is mistaken for another one. In Python, use `pathlib.Path(path).as_uri()`. The name of the file has no line break or other control character. `name` is required, but paihuo does not use it yet.
- Only regular files that exist in this folder are taken, those in subfolders included. A file elsewhere, or a link that leads elsewhere, is not: it is missing in `files`, paihuo writes one line to its own stderr, and the turn goes on.
- At most 20 in a turn; all paths together, written as JSON, at most 5000 characters. The next turn begins with none; the earlier files stay where they are.
- Send it before you answer `session/prompt`. Send some text as well, so that the user knows what the file is.
- The folder is deleted together with the logs of the session. paihuo looks only once, when you hand the file back, whether it is in this folder; it does not open it, check what is in it or copy it. For a task on another machine, the path is one of that machine.
- You may also keep data of your own in the folder, such as what you need to go on with a conversation.

### Waiting, time limits and cancelling

- **Silence.** If a turn has no output on stdout for 120 seconds (stderr does not count), paihuo takes it for stuck: the turn fails and the session ends. If something takes long, report a tool call first, and its end afterwards. In between, this rule does not hold. The user does not see the `title` at present:

  ```json
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "tool_call", "toolCallId": "wait-1", "title": "Waiting for the app", "status": "in_progress"}}}
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "echo-1", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "wait-1", "status": "completed"}}}
  ```

- **Time limit.** A turn may take 600 seconds, or the `timeout` that the user sets in `plugins.json`. After that paihuo cancels it as described next; the turn fails and the session ends.
- **Cancelling.** When the user calls `/stop` or `/archive` during a turn, when a turn was silent for 120 seconds, when its time is up or when paihuo itself stops, you get a notification:

  ```json
  {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "echo-1"}}
  ```

  Stop what you are doing, then answer the open `session/prompt` with `{"stopReason": "cancelled"}`. You have 3 seconds. So keep reading stdin while you work, for example by working in another thread.
- **The end.** Then paihuo sends SIGTERM to your process and to the ones it started, and SIGKILL to what is left after 2 seconds. An idle session that is ended by `/stop` or `/archive`, or after 15 idle minutes, goes straight to this step, without `session/cancel`. If `multi_turn` is `false`, this step comes as soon as you answer `session/prompt`, so tidy up before you answer.
- **stdin closes.** This is the only sign if paihuo dies unexpectedly. When stdin ends, end the programs that you started and then exit; nobody else will end them or your process.

### Permissions

The user decides about `permission` in `plugins.json`: `work` or `readonly`. Before you change anything (write a file, send a message, spend money), send this request and wait for the answer:

```json
{"jsonrpc": "2.0", "id": "ask-1", "method": "session/request_permission", "params": {"sessionId": "echo-1", "toolCall": {"toolCallId": "write-1", "title": "Write notes.txt"}, "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"}, {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}}
```

paihuo answers at once, without asking the user. With `work` it picks the option of the kind `allow_once` or `allow_always`, with `readonly` the one of the kind `reject_once` or `reject_always`:

```json
{"jsonrpc": "2.0", "id": "ask-1", "result": {"outcome": {"outcome": "selected", "optionId": "yes"}}}
```

If there is no such option, or the turn is being cancelled, the answer is `{"outcome": {"outcome": "cancelled"}}`, which means no. Any other request of yours, such as `fs/read_text_file`, gets the error `-32601`: paihuo does not offer it, so read and write files yourself.

`_meta.paihuo.permission` in `session/new` and `session/resume` says which of the two it is, too. Use it if you cannot ask before every step, for example because you drive an app that acts by itself: with `readonly`, stop the app as soon as it does what it should not, and say in the error how to allow it. An older paihuo does not send this field; then take it for `readonly`.

### Environment

The process gets only these environment variables, and only if they are set:

- `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, every `LC_*`, `TMPDIR`, `TZ`
- What it takes to reach desktop apps on Linux: `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`
- Those that you name in `env`

Proxy settings such as `HTTPS_PROXY` have to be named in `env` too. A variable that is a `token_env` in `a2a-targets.json` or `nodes.json`, or whose name begins with `PAIHUO_`, is never passed on, even if you name it. Tell your users which variables to set, and that they belong in the environment that paihuo is started with. If one is missing, say so in a sentence instead of crashing.

It is better to read a secret from a file, such as `~/.config/<your plugin>/token` with the mode 0600, than from a variable: users would often have to write the variable into the config file of a service.

This is not a sandbox. Your program runs as the user and can read and change the user's files. The user trusts you: do only what your description says.

### stderr and files

- stderr is kept in the user's `logs/<sid>.stderr.log`, up to 2 MB for a session. If the process exits unexpectedly, its last 2000 bytes are part of the error message. Write no keys there.
- An update replaces the whole folder of the plugin. Keep what has to last somewhere else, such as `~/.config/<your plugin>/`.
- The working directory is not the folder of the plugin. To read a file of your own, start from the location of the program itself, or write `./name` in `args`.

### Checking

```bash
python3 paihuo.py --check-plugin <folder> --target <target> --prompt "a sentence"
```

The plugin does not have to be enabled, paihuo does not have to run, and nothing is left behind. The command checks the manifest and lists all problems at once. Then it starts the plugin in a temporary folder, does `initialize` and `session/new` and prints the answers. With `--prompt` it also does one turn and prints the text, the `RESULT:` line and how the turn ended. Files that you hand back are listed as `ok    file: …`; one that is not taken is a `FAIL`. Finally it tells the plugin to stop and looks whether the process is gone. `--target` takes the bare name, such as `plain`, not `echo:plain`; without it, the first target is used.

- `ok` is fine, `note` is for your information, `FAIL` has to be fixed. The exit code is 1 with a `FAIL`, else 0.
- It runs the code of paihuo itself, with the same rules for time limits and silence. `permission` is `readonly`, and requests for one are answered like that.
- It names the variables in `env` that are not set. If the value of a declared variable shows up in the output, it is replaced with `[token]`, unless it is shorter than 4 characters.
- It does not try what you do after a permission is given, `folder` / `model` / `effort`, a second turn, or cancelling. Enable the plugin with `work` and try them, `/send` and `/stop` included.
- Coding agents should read [CONTRIBUTING_AGENT.md](../CONTRIBUTING_AGENT.md) (adapter boundaries: no kernel edits, no credential reads, `RESULT:` conclusions, `work`/`readonly`, loopback). CI runs the contract suite:

```bash
python3 -m unittest tests.test_plugin_contract -v
```

### Going on after the end of a session (optional)

After a session has ended because of idle time, `/stop`, a timeout, a crash or a restart of paihuo, a `/send` of the user is a 410 by default. If your program keeps the conversation itself and can open it again, say so in the answer to `initialize`, as in the first line below. `/send` then starts a new process, and its second step is not `session/new` but a request like the one in the second line. Open the conversation and answer `{}`; `session/prompt` follows:

```json
{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {"sessionCapabilities": {"resume": {}}}}}
{"jsonrpc": "2.0", "id": 2, "method": "session/resume", "params": {"cwd": "/Users/me/paihuo/workspace", "mcpServers": [], "_meta": {"paihuo": {"target": "plain", "permission": "work", "model": "big"}}, "sessionId": "echo-1"}}
```

- `"sessionCapabilities": {"resume": {}}` stands for `session/resume`, `"loadSession": true` for `session/load`. One of them is enough. If you name both, paihuo uses `session/resume`, and `session/load` only after the answer `-32601`.
- ACP says that `session/load` first sends the whole conversation again in `session/update` messages and then answers; `session/resume` does not send it. Until paihuo sends the next `session/prompt`, it records no `session/update` from you, and it answers every permission request with `cancelled`. It sends the prompt only when you have written nothing for 0.3 seconds after your answer.
- `sessionId` is the one that you gave in `session/new`, so every conversation needs an id of its own; the fixed `echo-1` of the example will not do. `cwd` and `_meta` are as at the start too, unless your manifest no longer accepts `model` or `effort`, or a `/send` has changed them: then you get the last values. `permission` is what the user allows now.
- If you no longer have the conversation, answer with the error `-32002`; the user gets a 410, as with `-32601` and `-32602`. Any other error is a 502 with your words in `stderr`, and the user can try again. Opening has to be done within 45 seconds.
- A turn that was cut off is not repeated. When the next message comes, the conversation has to be in a state in which it can go on.
- Save each message when it comes, not when your program exits: the process may be ended at once.

### If you drive a desktop app

Some apps, such as Doubao, have no interface for programs: all you can do is open the window, type and wait for the answer. Advice for such a plugin:

- [ ] One question, one answer: `"multi_turn": false`. Every task begins a new conversation and never goes into one of the user's own
- [ ] One at a time: `"concurrent": 1`, so that tasks do not fight for the window
- [ ] If the app is not installed, not open or not signed in, or the text field cannot be found, answer `session/new` or `session/prompt` with an error that says what the user has to do. Do not wait for ever
- [ ] Send a `tool_call` while the app works on its answer, or the turn fails after 120 seconds. Pass on the answer as it grows
- [ ] End the turn only when the answer is complete, for example when the stop button is gone and the text no longer changes
- [ ] After `session/cancel`, press stop in the app as well
- [ ] Write the `RESULT:` line yourself, or give the task to the app as it is and let the app write it
- [ ] Close the windows that you opened before you answer `session/prompt`
- [ ] Do not read the login that the app has stored. If you need a debug port, connect only to this computer
- [ ] Say in your description: that the text of a task goes to this app; which program needs a permission in System Settings → Privacy & Security → Accessibility on macOS; and whether the plugin moves the mouse or uses the keyboard

### Publishing

Put the folder wherever you like, for example into a git repository. Users copy it to `plugins/<name>/` themselves, and replace the whole folder to update it; paihuo downloads nothing and updates nothing. Change `version` when the behaviour changes.
