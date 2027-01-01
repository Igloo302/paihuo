# 把任务发给一个网址

[English below](#send-a-task-to-a-web-address)

有些服务没有命令行，也不支持 A2A，对外只有一个能 POST 的网址，例如飞书 Aily、Dify、扣子（Coze）、n8n、Make，或公司自己写的机器人。装上这个插件，它们就成了 paihuo 的目标 `webhook:<名字>`：任务发过去，回答拿回来。只用替身服务测过，还没有用真的账号试过。

适合：

- 本机干完活，请有公司内部权限的云端 AI 同事收尾：发周报、同步状态、建工单。
- 查公司的知识库，只拿一行结论回来。
- 和 `cli:`、`acp:` 的任务一起批派，一起等结果。
- 触发固定的自动化流程。

不适合：

- 只是收发消息、读写文档：直接用那个服务的命令行或 MCP。
- 要用本机文件夹、改代码、跑测试，或要来回说好几轮：派给 `cli:` 或 `acp:`。
- 让外面的服务给 paihuo 派活：这个插件只往外发。

## 安装

1. 复制插件。paihuo 不在 `~/.paihuo` 的话，下面都换成它的文件夹：

   ```bash
   mkdir -p ~/.paihuo/plugins
   cp -R ~/.paihuo/examples/webhook ~/.paihuo/plugins/webhook
   ```

2. 把这一项加进 `~/.paihuo/plugins.json` 的方括号里。往外发请求要有 `work`，写 `readonly` 就什么都发不出去：

   ```json
   [
     {"name": "webhook", "permission": "work"}
   ]
   ```

## 第一个目标

这里用飞书 Aily，别的服务见「例子」，步骤一样。

1. 在 Aily 里准备好一个工作流技能：不能有提问节点，也不能有「使用用户身份授权」的节点，否则任务里选不到它；结束节点输出 `answer`。再建一个「自定义触发」的任务：参数叫 `prompt`，选「同步响应」，选这个技能，把 `prompt` 接到它的输入。提交，再发布应用。
2. 把地址和令牌各存成一个只有你能读的文件。每次运行一条命令，粘贴，按回车，再按 Ctrl-D：

   ```bash
   mkdir -p ~/.config/paihuo-webhook
   ```

   ```bash
   (umask 077; cat > ~/.config/paihuo-webhook/feishu-aily.url)
   ```

   ```bash
   (umask 077; cat > ~/.config/paihuo-webhook/feishu-aily.token)
   ```

3. 写设置 `~/.config/paihuo-webhook/targets.json`。示例文件里正好是这个目标：

   ```bash
   (umask 077; cp -n ~/.paihuo/examples/webhook/targets.example.json ~/.config/paihuo-webhook/targets.json)
   ```

4. 检查设置，并把目标的名字写进插件：

   ```bash
   python3 ~/.paihuo/plugins/webhook/webhook.py apply
   ```

5. 不经过 paihuo 试一次。这会真的发出去：

   ```bash
   python3 ~/.paihuo/plugins/webhook/webhook.py try feishu-aily "用一句话介绍你自己"
   ```

6. 派给它，然后用返回的 `sid` 查 `/wait` 和 `/show`，和别的目标一样：

   ```bash
   KEY=$(cat ~/.paihuo/api-key.txt)
   curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"target": "webhook:feishu-aily", "text": "用一句话介绍你自己", "report": true}' http://127.0.0.1:8977/start
   ```

加了、删了目标，改了名字或环境变量的名字，或更新了插件，都要再运行一次 `apply`。别的设置改了马上生效。`webhook.py list` 列出所有目标，不显示密钥。`paihuo check-plugin ~/.paihuo/plugins/webhook` 也能检查，不会发请求；它说 `WEBHOOK_TARGETS` 没有设置，不用管。没有 `paihuo` 命令的话，用 `python3 ~/.paihuo/paihuo.py --check-plugin ~/.paihuo/plugins/webhook`。不要加 `--prompt`：检查时不允许往外发，那一轮一定失败。

## 设置

`targets.json` 是 `{"targets": [...]}`，每个目标一项。设置、地址和令牌的文件都必须是你的，别人不能读（`chmod 600`），否则不用。

| 字段 | 不写时 | 写什么 |
| --- | --- | --- |
| `id` | 必填 | 目标的名字，最多 64 个字母、数字或 `.` `_` `-` |
| `description` | 空 | 它能做什么，最多 400 字。`webhook.py list` 会显示；paihuo 的 `/targets` 目前还不显示([#104](https://github.com/Igloo302/paihuo/issues/104)) |
| `url_file`、`url`、`url_env` | 必填，选一个 | 存着地址的文件、地址本身，或存着地址的环境变量名。很多地址里就有密钥，所以最好用文件。只能是 `https`；本机的服务可以用 `http` |
| `token_file`、`token_env` | 不带令牌 | 存着令牌的文件，或环境变量名。令牌不能直接写在设置里 |
| `auth_header` | `Authorization` | 令牌放在哪个请求头里 |
| `auth_scheme` | `Bearer` | 令牌前面的词；写 `""` 就只发令牌 |
| `method` | `POST` | 也可以是 `PUT` 或 `PATCH` |
| `headers` | 只有 `Content-Type: application/json` | 其他请求头。不能放令牌、Cookie，也不能放 `Host` 这类由插件自己写的 |
| `body_template` | 必填 | 要发的 JSON。值里的 `{{prompt}}` 换成任务的文字，`{{sid}}` 换成任务的 `sid`（`try` 时是一个临时编号）。引号和换行不会弄坏它 |
| `mode` | `sync` | `sync` 等对方回答；`fire_and_forget` 只触发，不等结果 |
| `timeout_sec` | `90` | 从连接到收完回答，最多等几秒，1 到 540 |
| `ok` | 不检查 | 回答里必须有的值，例如 `{"code": 0}`。`0` 和 `"0"` 不一样。很多服务出错时也返回 200，这时要靠它 |
| `response_path` | 整个回答就是文字 | 文字在回答的哪里，例如 `data.answer`；列表用数字，从 0 起。中间的值如果是写成文字的 JSON，也能往里找 |
| `extract` | 不写 | 写 `last-line`：回答里没有 `RESULT:` 行时，用最后一行当结论 |

- 相对路径从 `targets.json` 所在的文件夹算起，也可以用 `~`。
- 用环境变量的话，要设在启动 paihuo 的环境里，后台服务读不到你终端里的变量，所以文件更省事。名字不能以 `PAIHUO_` 开头，paihuo 从不把这样的变量给插件。名字写成 `SVC_TOKEN` 这样的大写：别的写法如果在运行 `apply` 的地方没有设置，会被当成误写进来的令牌。
- 想把设置放在别处，在启动 paihuo 的环境里，和运行 `apply` 时，都把 `WEBHOOK_TARGETS` 设成它的绝对路径。

## 结论

- `sync`：对方的回答原样给你，里面的地址和令牌会遮住。结论是其中最后一行 `RESULT:`；没有的话 `found` 是 `false`，请看全文。对方是能听懂话的 AI 时，派活带上 `"report": true`，它就会写这一行。
- `fire_and_forget`：结论是「已触发，没有等结果」和状态码。这只说明对方收下了，不是做完了。
- 取不到回答里的文字就算失败，不会拿原始回答当结论。

## 例子

字段照官方文档写（2026-12-25 查看），没有用真的账号试过。文件名、`prompt`、`text`、`answer` 这些名字换成你自己的。每个例子是一项，放进 `{"targets": [...]}` 的方括号里。

**飞书 Aily**，[自定义触发器](https://aily.feishu.cn/hc/1u7kleqg_x7vl16zz)。文档写同步响应最多 30 秒，[旧一些的一页](https://www.feishu.cn/content/x7vl16zz)写 100 秒，所以 `timeout_sec` 留得更长。更久的事，另建一个选「异步响应」的任务，用下面第二个例子，结果在飞书里看。飞书[「AI 同事」的 Webhook 任务](https://www.feishu.cn/hc/zh-CN/articles/686845548469)是另一个产品，文档没写回答的格式，所以这里没有例子。

```json
{
  "id": "feishu-aily",
  "description": "飞书 Aily：查企业知识。看不到本机文件，只答一轮，30 秒内要做完。",
  "url_file": "~/.config/paihuo-webhook/feishu-aily.url",
  "token_file": "~/.config/paihuo-webhook/feishu-aily.token",
  "body_template": {"prompt": "{{prompt}}"},
  "timeout_sec": 110,
  "ok": {"data.code": "0"},
  "response_path": "data.data.answer"
}
```

```json
{
  "id": "feishu-aily-trigger",
  "description": "只触发飞书 Aily 里的流程，结果在飞书里看。",
  "url_file": "~/.config/paihuo-webhook/feishu-aily-trigger.url",
  "token_file": "~/.config/paihuo-webhook/feishu-aily-trigger.token",
  "body_template": {"prompt": "{{prompt}}"},
  "mode": "fire_and_forget",
  "ok": {"data.code": "0"}
}
```

**Dify 工作流**，[Run Workflow](https://docs.dify.ai/en/api-reference/workflow-runs/run-workflow)。先发布应用，在应用里建 API key。自己部署的，换成你的 API 地址。

```json
{
  "id": "dify-workflow",
  "description": "Dify 工作流：只答一轮。看不到本机文件。",
  "url": "https://api.dify.ai/v1/workflows/run",
  "token_file": "~/.config/paihuo-webhook/dify-workflow.token",
  "body_template": {
    "inputs": {"query": "{{prompt}}"},
    "response_mode": "blocking",
    "user": "paihuo"
  },
  "ok": {"data.status": "succeeded"},
  "response_path": "data.outputs.result"
}
```

**Dify 对话应用**，[Send Chat Message](https://docs.dify.ai/en/api-reference/chat-messages/send-chat-message)。Chatflow 和 Chatbot 可以，Agent 应用不行：它们只能流式返回。

```json
{
  "id": "dify-chat",
  "description": "Dify 知识库问答：只答一轮。看不到本机文件。",
  "url": "https://api.dify.ai/v1/chat-messages",
  "token_file": "~/.config/paihuo-webhook/dify-chat.token",
  "body_template": {
    "inputs": {},
    "query": "{{prompt}}",
    "response_mode": "blocking",
    "user": "paihuo"
  },
  "ok": {"event": "message"},
  "response_path": "answer"
}
```

**Coze 工作流**，[Run workflow](https://www.coze.com/open/docs/developer_guides/workflow_run)。先发布工作流，令牌要有运行工作流的权限。结束节点返回文本而不是变量时，`response_path` 多半要写 `data`；文档没有说，用 `try` 看。国内的[扣子](https://docs.coze.cn/developer_guides_workflow_run)（[现在叫 TRAE 轻量版](https://docs.coze.cn/coze-brand-upgrade-for-team)）格式相同，90 秒内要做完。那一页写的地址是 `https://bot-open-api.bytedance.net/v1/workflow/run`，[官方 SDK](https://github.com/coze-dev/coze-py) 用的是 `https://api.coze.cn/v1/workflow/run`，用 `try` 看哪个能用。

```json
{
  "id": "coze-workflow",
  "description": "Coze 工作流：只答一轮。看不到本机文件。",
  "url": "https://api.coze.com/v1/workflow/run",
  "token_file": "~/.config/paihuo-webhook/coze.token",
  "body_template": {
    "workflow_id": "<workflow id>",
    "parameters": {"input": "{{prompt}}"}
  },
  "timeout_sec": 100,
  "ok": {"code": 0},
  "response_path": "data.output"
}
```

**n8n**，[Webhook](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook) 和 [Respond to Webhook](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.respondtowebhook) 节点。Webhook 节点选 POST 和 Header Auth（头的名字 `X-Api-Key`），Respond 选 Using 'Respond to Webhook' Node，由那个节点返回 `{"answer": ...}`。发布工作流，用 Production URL。

```json
{
  "id": "n8n-workflow",
  "description": "n8n 工作流：固定流程，返回结果。看不到本机文件。",
  "url_file": "~/.config/paihuo-webhook/n8n.url",
  "token_file": "~/.config/paihuo-webhook/n8n.token",
  "auth_header": "X-Api-Key",
  "auth_scheme": "",
  "body_template": {"text": "{{prompt}}", "task": "{{sid}}"},
  "response_path": "answer"
}
```

**Make**，[Webhooks](https://apps.make.com/gateway)。Custom webhook 加上 API key，最后一个模块是 Webhook response，返回 JSON `{"answer": ...}`；场景设成立即运行并打开。没有这个模块，或超过 180 秒时，Make 只返回 `Accepted`，任务会失败；只想触发就改成 `fire_and_forget`，去掉 `response_path`。

```json
{
  "id": "make-scenario",
  "description": "Make 场景：固定流程，返回结果。看不到本机文件。",
  "url_file": "~/.config/paihuo-webhook/make.url",
  "token_file": "~/.config/paihuo-webhook/make.token",
  "auth_header": "x-make-apikey",
  "auth_scheme": "",
  "body_template": {"text": "{{prompt}}", "task": "{{sid}}"},
  "timeout_sec": 190,
  "response_path": "answer"
}
```

## 失败时

最要紧的是第一句。批派时结果会被截短，这一句也还在：

| 看到的 | 意思 |
| --- | --- |
| `Nothing was sent` | 什么都没发出去，改好再派。`/start` 返回 502 时也是这样 |
| `The service may be at work already` | 请求已经发出，对方可能没收到，也可能正在做或已经做完。**先去对方那里看，不要直接再派。** 插件自己从不重发 |

`Reason:` 后面是原因，`It said:` 后面是对方的原话：

| 看到的 | 怎么办 |
| --- | --- |
| `the plugin may not post` | 在 `plugins.json` 里给它写 `"permission": "work"` |
| `is not there`、`there is no target` | 还没有设置，或名字变了：写好 `targets.json`，运行 `apply` |
| `unknown webhook target` | `plugin.json` 里还没有这个名字：运行 `apply`。什么都没发出去。刚复制或更新了插件，`/targets` 里只有 `webhook:run-apply-first`，也是这个原因 |
| `can be read by others` | 对那个文件运行 `chmod 600` |
| `is not set here` | 环境变量没有设在启动 paihuo 的环境里。改用文件更省事 |
| `HTTP 401`、`HTTP 403` | 令牌、`auth_header` 或 `auth_scheme` 不对，或对方还没发布 |
| `HTTP 404` | 地址不对，或任务、工作流没有发布、没有打开 |
| `HTTP 429`、`HTTP 500` | 对方太忙，或出错了 |
| `a redirect to` | 对方要转到别处。插件从不跟随，把最终的地址写进设置 |
| `no answer within` | 超过了 `timeout_sec` |
| `check response_path` | 回答里没有这个字段，或者它是空的、不是文字。消息里写了有哪些字段 |
| `ok does not fit` | 状态码正常，但回答说没做成。消息里有对方的原话 |
| `the answer is not JSON` | 对方返回了一段文字，常常是说它只收下了请求 |
| `the answer is JSON`、`the answer looks like JSON` | 没有写 `response_path`，对方返回的却是 JSON：写上文字在哪里。读不出来的那种，多半是没有收完整 |
| `the certificate of` | 证书过期、和地址对不上，或这台电脑的 Python 不认识签发它的机构。没有办法跳过检查 |

## 安全

- 任务的文字会离开这台电脑，发给那个服务。涉及机密内容时，先问过用户再派。除了 `body_template` 里的内容，插件不发别的：不发文件，也不发本机的路径。
- 整个地址都当作密钥。消息、日志和 `list` 里只有协议和主机，对方回答里的地址和令牌也会遮住。正常的回答里，如果只出现地址中的一段，像密钥的才遮住：至少 8 个字符，又有字母又有数字，或至少 20 个字母。别的可能只是普通的词，会留着。
- 证书一定检查，跳转从不跟随，也不用 Cookie。
- 一个任务只发一次请求。超时、429、5xx、断线、取消之后都不会自己再发。

## 限制

- 只做一轮，不能 `/send`。`folder`、`model` 和 `effort` 不起作用，列在 `ignored` 里。
- `/stop` 会马上断开连接，但对方多半还会做下去。
- 回答最多 1 MB，要是 UTF-8。`plugins.json` 里的 `timeout` 要比 `timeout_sec` 大，不写就是 600 秒，够用。
- 不用代理设置（`HTTPS_PROXY` 等）。证书要由这台电脑的 Python 认识的机构签发，公司自己签发的一般不行。
- 不接收对方的回调，也不去查以后的结果。
- 对方不能反过来提问：选不含提问、不用中途审批的流程。
- `{{prompt}}` 只能放在普通的值里。对方要的是写成文字的 JSON 时，任务里的引号会弄坏它。
- 插件从会话的文件夹知道 `sid`，所以每个任务会在 `logs/files/` 里留下一个空文件夹，和日志一起清理。

## 更新、停用

- 更新：删掉 `~/.paihuo/plugins/webhook`，再复制一次，然后运行 `apply`。设置在 `~/.config/paihuo-webhook` 里，不受影响。
- 停用：从 `plugins.json` 里删掉那一项。不再用了，就把 `~/.config/paihuo-webhook` 也删掉，并在对方那里停用令牌。

---

# Send a task to a web address

Some services have no command line and no A2A, only an address that takes a POST: Feishu Aily, Dify, Coze, n8n, Make, or a robot that your company has written. With this plugin they become targets of paihuo, `webhook:<name>`: the task goes out, the answer comes back. Tested with stand-ins only, not yet with a real account.

Good for:

- Work is done on this computer, and an AI colleague in the cloud, with rights inside the company, finishes it: sends the weekly report, updates a status, opens a ticket.
- A question to the knowledge base of the company, with a single line as the result.
- Tasks in one batch with those for `cli:` and `acp:`, and one wait for all of them.
- Starting an automation with fixed steps.

Not for:

- Sending messages or reading and writing documents only: use the command line or the MCP server of that service.
- Tasks that need a local folder, change code, run tests or take several turns: use `cli:` or `acp:`.
- Services outside that want to give tasks to paihuo: this plugin only sends.

## Install

1. Copy the plugin. If paihuo is not in `~/.paihuo`, use its folder instead, here and below:

   ```bash
   mkdir -p ~/.paihuo/plugins
   cp -R ~/.paihuo/examples/webhook ~/.paihuo/plugins/webhook
   ```

2. Add this entry inside the brackets of `~/.paihuo/plugins.json`. Sending needs `work`; with `readonly` nothing goes out:

   ```json
   [
     {"name": "webhook", "permission": "work"}
   ]
   ```

## The first target

This one is Feishu Aily. For other services see "Examples"; the steps are the same.

1. Prepare a workflow skill in Aily. It must have no question nodes and no nodes with 使用用户身份授权 (authorization as the user), or the task cannot choose it; its end node gives out `answer`. Then make a task of the kind 自定义触发 (custom trigger): a parameter called `prompt`, 同步响应 (synchronous response), and this skill, with `prompt` connected to its input. Submit it, then publish the app.
2. Store the address and the token, each in a file that only you can read. Run one command at a time, paste, press Enter, then Ctrl-D:

   ```bash
   mkdir -p ~/.config/paihuo-webhook
   ```

   ```bash
   (umask 077; cat > ~/.config/paihuo-webhook/feishu-aily.url)
   ```

   ```bash
   (umask 077; cat > ~/.config/paihuo-webhook/feishu-aily.token)
   ```

3. Write the settings, `~/.config/paihuo-webhook/targets.json`. The example file has just this target:

   ```bash
   (umask 077; cp -n ~/.paihuo/examples/webhook/targets.example.json ~/.config/paihuo-webhook/targets.json)
   ```

4. Check the settings, and put the names of the targets into the plugin:

   ```bash
   python3 ~/.paihuo/plugins/webhook/webhook.py apply
   ```

5. Try it once without paihuo. This really sends it:

   ```bash
   python3 ~/.paihuo/plugins/webhook/webhook.py try feishu-aily "用一句话介绍你自己"
   ```

6. Hand it a task, then ask `/wait` and `/show` with the `sid` that comes back, as with any other target:

   ```bash
   KEY=$(cat ~/.paihuo/api-key.txt)
   curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"target": "webhook:feishu-aily", "text": "用一句话介绍你自己", "report": true}' http://127.0.0.1:8977/start
   ```

Run `apply` again after you add or remove a target, change a name or the name of a variable, or update the plugin. Any other change counts at once. `webhook.py list` shows all targets and no secret. `paihuo check-plugin ~/.paihuo/plugins/webhook` checks it too and sends nothing; that `WEBHOOK_TARGETS` is not set does not matter. Without the `paihuo` command, use `python3 ~/.paihuo/paihuo.py --check-plugin ~/.paihuo/plugins/webhook`. Leave out `--prompt`: a check may not post, so such a turn always fails.

## Settings

`targets.json` is `{"targets": [...]}` with one entry for each target. The files with the settings, the addresses and the tokens have to be yours, and nobody else may read them (`chmod 600`); otherwise they are not used.

| Field | If left out | What to write |
| --- | --- | --- |
| `id` | required | The name of the target: at most 64 letters, digits or `.` `_` `-` |
| `description` | empty | What it can do, at most 400 characters. `webhook.py list` shows it; `/targets` of paihuo does not yet ([#104](https://github.com/Igloo302/paihuo/issues/104)) |
| `url_file`, `url`, `url_env` | required, one of them | The file with the address, the address itself, or the name of an environment variable that has it. Many addresses have a key in them, so a file is best. Only `https`; `http` works for services on this computer |
| `token_file`, `token_env` | no token | The file with the token, or the name of an environment variable. The token itself does not belong in the settings |
| `auth_header` | `Authorization` | The header for the token |
| `auth_scheme` | `Bearer` | The word before the token; `""` sends only the token |
| `method` | `POST` | `PUT` and `PATCH` work too |
| `headers` | only `Content-Type: application/json` | Other headers. No token, no cookie, and none that the plugin sets itself, such as `Host` |
| `body_template` | required | The JSON to send. In its values, `{{prompt}}` becomes the text of the task and `{{sid}}` its `sid` (with `try`, an id for the moment). Quotes and line breaks do not break it |
| `mode` | `sync` | `sync` waits for the answer; `fire_and_forget` only starts something and does not wait for a result |
| `timeout_sec` | `90` | The seconds from the connection to the end of the answer, 1 to 540 |
| `ok` | no check | What has to be in the answer, such as `{"code": 0}`. `0` and `"0"` are different. Many services return 200 for an error as well, and only this tells the two apart |
| `response_path` | the whole answer is the text | Where the text is in the answer, such as `data.answer`; a number for a list, from 0. If a value on the way is JSON written as text, the path goes on inside it |
| `extract` | left out | `last-line`: if the answer has no `RESULT:` line, its last line becomes the result |

- A relative path starts at the folder of `targets.json`; `~` works too.
- Variables have to be set in the environment that paihuo is started with. A service in the background does not have those of your terminal, so files are easier. Their names must not begin with `PAIHUO_`: paihuo never gives such a variable to a plugin. Write them in capitals, such as `SVC_TOKEN`: any other name that is not set where you run `apply` is taken for a token in the wrong place.
- To keep the settings somewhere else, set `WEBHOOK_TARGETS` to their absolute path, both in the environment that paihuo is started with and when you run `apply`.

## The result

- `sync`: you get the answer as it is, with the address and the token hidden. The result is its last `RESULT:` line; without one, `found` is `false`, so read the whole text. If an AI that understands you is on the other side, send the task with `"report": true`, and it will write that line.
- `fire_and_forget`: the result is "triggered, but nobody waited for the result" with the status. It only means that the other side took it, not that the work is done.
- If the text cannot be found in the answer, the task fails. The raw answer is never passed off as a result.

## Examples

The fields are those of the official documents (read on 2026-12-25); none was tried with a real account. Replace the names of files and names such as `prompt`, `text` and `answer` with your own. Each example is one entry: put it inside the brackets of `{"targets": [...]}`.

**Feishu Aily**, [custom trigger](https://aily.feishu.cn/hc/1u7kleqg_x7vl16zz). The document gives a synchronous response 30 seconds, and [an older page](https://www.feishu.cn/content/x7vl16zz) 100, so `timeout_sec` is longer than both. For longer work, make another task with 异步响应 (asynchronous response) and use the second example; the result is in Feishu. [The webhook tasks of the "AI 同事"](https://www.feishu.cn/hc/zh-CN/articles/686845548469) of Feishu are another product. Its documents do not describe the answer, so there is no example here.

```json
{
  "id": "feishu-aily",
  "description": "Feishu Aily: looks things up in the company. One answer within 30 seconds; it does not see local files.",
  "url_file": "~/.config/paihuo-webhook/feishu-aily.url",
  "token_file": "~/.config/paihuo-webhook/feishu-aily.token",
  "body_template": {"prompt": "{{prompt}}"},
  "timeout_sec": 110,
  "ok": {"data.code": "0"},
  "response_path": "data.data.answer"
}
```

```json
{
  "id": "feishu-aily-trigger",
  "description": "Only starts a flow in Feishu Aily; the result is in Feishu.",
  "url_file": "~/.config/paihuo-webhook/feishu-aily-trigger.url",
  "token_file": "~/.config/paihuo-webhook/feishu-aily-trigger.token",
  "body_template": {"prompt": "{{prompt}}"},
  "mode": "fire_and_forget",
  "ok": {"data.code": "0"}
}
```

**Dify workflow**, [Run Workflow](https://docs.dify.ai/en/api-reference/workflow-runs/run-workflow). Publish the app first and make an API key in it. If you host it yourself, use your own API address.

```json
{
  "id": "dify-workflow",
  "description": "A Dify workflow. One answer; it does not see local files.",
  "url": "https://api.dify.ai/v1/workflows/run",
  "token_file": "~/.config/paihuo-webhook/dify-workflow.token",
  "body_template": {
    "inputs": {"query": "{{prompt}}"},
    "response_mode": "blocking",
    "user": "paihuo"
  },
  "ok": {"data.status": "succeeded"},
  "response_path": "data.outputs.result"
}
```

**Dify chat app**, [Send Chat Message](https://docs.dify.ai/en/api-reference/chat-messages/send-chat-message). For Chatflow and Chatbot, not for Agent apps, which can only stream.

```json
{
  "id": "dify-chat",
  "description": "Questions to a Dify knowledge base. One answer; it does not see local files.",
  "url": "https://api.dify.ai/v1/chat-messages",
  "token_file": "~/.config/paihuo-webhook/dify-chat.token",
  "body_template": {
    "inputs": {},
    "query": "{{prompt}}",
    "response_mode": "blocking",
    "user": "paihuo"
  },
  "ok": {"event": "message"},
  "response_path": "answer"
}
```

**Coze workflow**, [Run workflow](https://www.coze.com/open/docs/developer_guides/workflow_run). Publish the workflow first; the token needs the right to run workflows. If the end node returns a text and not variables, `response_path` probably has to be `data`; the documents do not say, so see with `try`. The Chinese [扣子](https://docs.coze.cn/developer_guides_workflow_run) ([now called TRAE 轻量版](https://docs.coze.cn/coze-brand-upgrade-for-team)) has the same format and a limit of 90 seconds. That page has the address `https://bot-open-api.bytedance.net/v1/workflow/run`, the [official SDK](https://github.com/coze-dev/coze-py) uses `https://api.coze.cn/v1/workflow/run`; see with `try` which one works.

```json
{
  "id": "coze-workflow",
  "description": "A Coze workflow. One answer; it does not see local files.",
  "url": "https://api.coze.com/v1/workflow/run",
  "token_file": "~/.config/paihuo-webhook/coze.token",
  "body_template": {
    "workflow_id": "<workflow id>",
    "parameters": {"input": "{{prompt}}"}
  },
  "timeout_sec": 100,
  "ok": {"code": 0},
  "response_path": "data.output"
}
```

**n8n**, the nodes [Webhook](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook) and [Respond to Webhook](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.respondtowebhook). In the Webhook node choose POST and Header Auth (name of the header: `X-Api-Key`), and Using 'Respond to Webhook' Node for Respond; that node returns `{"answer": ...}`. Publish the workflow and use the Production URL.

```json
{
  "id": "n8n-workflow",
  "description": "An n8n workflow with fixed steps. It gives a result and does not see local files.",
  "url_file": "~/.config/paihuo-webhook/n8n.url",
  "token_file": "~/.config/paihuo-webhook/n8n.token",
  "auth_header": "X-Api-Key",
  "auth_scheme": "",
  "body_template": {"text": "{{prompt}}", "task": "{{sid}}"},
  "response_path": "answer"
}
```

**Make**, [Webhooks](https://apps.make.com/gateway). A Custom webhook with an API key, and as the last module a Webhook response that returns the JSON `{"answer": ...}`; let the scenario run immediately and switch it on. Without that module, or after 180 seconds, Make returns only `Accepted`, and the task fails. If you only want to start it, use `fire_and_forget` and take out `response_path`.

```json
{
  "id": "make-scenario",
  "description": "A Make scenario with fixed steps. It gives a result and does not see local files.",
  "url_file": "~/.config/paihuo-webhook/make.url",
  "token_file": "~/.config/paihuo-webhook/make.token",
  "auth_header": "x-make-apikey",
  "auth_scheme": "",
  "body_template": {"text": "{{prompt}}", "task": "{{sid}}"},
  "timeout_sec": 190,
  "response_path": "answer"
}
```

## If it fails

The first sentence matters most. It is still there when the results of a batch are cut short:

| What you see | What it means |
| --- | --- |
| `Nothing was sent` | Nothing has gone out: fix it and hand the task out again. The same goes for a 502 from `/start` |
| `The service may be at work already` | The request has gone out. The other side may not have it, may be at work, or may be done. **Look there first; do not just hand the task out again.** The plugin never sends it twice by itself |

After `Reason:` comes the reason, after `It said:` the words of the other side:

| What you see | What to do |
| --- | --- |
| `the plugin may not post` | Write `"permission": "work"` for it in `plugins.json` |
| `is not there`, `there is no target` | There are no settings yet, or a name has changed: write `targets.json`, then run `apply` |
| `unknown webhook target` | `plugin.json` does not have this name yet: run `apply`. Nothing was sent. It is the same if you have just copied or updated the plugin and `/targets` has only `webhook:run-apply-first` |
| `can be read by others` | Run `chmod 600` on that file |
| `is not set here` | The variable is not in the environment that paihuo is started with. A file is easier |
| `HTTP 401`, `HTTP 403` | The token, `auth_header` or `auth_scheme` is wrong, or the other side is not published yet |
| `HTTP 404` | The address is wrong, or the task or workflow is not published or not switched on |
| `HTTP 429`, `HTTP 500` | The other side is too busy or has failed |
| `a redirect to` | The other side points to another place. The plugin never follows; write the final address into the settings |
| `no answer within` | It took longer than `timeout_sec` |
| `check response_path` | The answer does not have this field, or it is empty or no text. The message names the fields that are there |
| `ok does not fit` | The status is fine, but the answer says that it did not work. The message has the words of the other side |
| `the answer is not JSON` | The other side sent a plain text, often to say that it only took the request |
| `the answer is JSON`, `the answer looks like JSON` | There is no `response_path`, but the other side sent JSON: write where the text is. If it cannot be read, it was probably cut off |
| `the certificate of` | It has expired, is for another name, or was signed by somebody whom the Python of this computer does not know. The check cannot be turned off |

## Security

- The text of a task leaves this computer and goes to that service. If it is confidential, ask the user first. The plugin sends only what is in `body_template`: no files and no local paths.
- The whole address counts as a secret. Messages, logs and `list` have only the protocol and the host; if the other side repeats the address or the token in its answer, they are hidden. If a good answer has only one part of the address, it is hidden if it looks like a key: at least 8 characters with letters and digits, or at least 20 letters. Anything else may be an ordinary word and stays.
- Certificates are always checked, redirects are never followed, and there are no cookies.
- One task is one request. After a timeout, a 429, a 5xx, a broken connection or a cancel, nothing is sent again by itself.

## Limits

- One turn only, no `/send`. `folder`, `model` and `effort` have no effect and are listed in `ignored`.
- `/stop` closes the connection at once, but the other side will mostly go on.
- An answer may have up to 1 MB and has to be UTF-8. `timeout` in `plugins.json` has to be longer than `timeout_sec`; without it, it is 600 seconds, which is enough.
- Proxy settings such as `HTTPS_PROXY` are not used. A certificate has to be from an authority that the Python of this computer knows; one that a company has signed itself mostly is not.
- It receives no callbacks and does not ask for a later result.
- The other side cannot ask back: choose workflows without questions or approvals.
- `{{prompt}}` belongs into a plain value. If the other side wants JSON written as text, quotes in the task will break it.
- The plugin knows the `sid` from the folder of the session, so every task leaves an empty folder in `logs/files/`, which is cleaned up with the logs.

## Update, turn off

- Update: delete `~/.paihuo/plugins/webhook`, copy it again, then run `apply`. The settings are in `~/.config/paihuo-webhook` and stay.
- Turn off: take the entry out of `plugins.json`. If you no longer need it, delete `~/.config/paihuo-webhook` too and revoke the token on the other side.
