# 在 Antigravity 应用里接 paihuo 的活

[English below](#tasks-of-paihuo-in-the-antigravity-app)

这是一个 Antigravity 插件。装好以后，派给 `a2a:antigravity` 的任务会出现在 Antigravity 应用里，paihuo 能看状态、拿答案、接着说、停止。只用替身测过，还没有在真的应用上试过。

## 装上

要有 macOS 或 Linux 上的 Antigravity 应用（2.35.1 或更新），已经登录；还要有 `python3`（3.9 或更新）。

1. 复制插件。paihuo 不在 `~/.paihuo` 的话，换成它的文件夹：

   ```bash
   mkdir -p ~/.gemini/config/plugins/paihuo
   cp -R ~/.paihuo/examples/antigravity/. ~/.gemini/config/plugins/paihuo/
   ```

2. 打开应用的 Plugins > Installed（旧一些的版本里，Plugins 叫 Customizations），应该有 paihuo。没有就等半分钟，还没有就重开一次应用。显示 Disabled 时，在 ⋮ 里选 Enable；它的 Automations 页里如果有开关，也要打开。
3. 把这一项加进 `a2a-targets.json` 的方括号里，不用重启 paihuo：

   ```json
   [
     {"name": "antigravity", "url": "http://127.0.0.1:18977/",
      "token_file": "~/.gemini/antigravity/sidecar_data/paihuo/a2a/data/token", "timeout": 1800}
   ]
   ```

4. 试一下，然后用返回的 `sid` 查 `/wait` 和 `/show`，和别的目标一样：

   ```bash
   KEY=$(cat ~/.paihuo/api-key.txt)
   curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"target": "a2a:antigravity", "text": "Say hello.", "report": true}' http://127.0.0.1:8977/start
   ```

## 怎么用

- 应用要开着。
- 任务都在应用给 paihuo 建的项目里运行。要让它读写某个文件夹，在应用里把那个文件夹加进这个项目，任务里写明是哪个；权限也在这个项目的设置里改。`/start` 的 `folder` 和 `model` 不起作用。
- 权限问题在应用里回答，paihuo 不会替你同意，`/pending` 里也看不到。等你回答的时间算在 `timeout` 里。
- `/send` 接着同一段对话，在应用里显示为系统消息。对话正忙时会失败，等它做完再发。
- 任务进行中你自己在应用里插了话，paihuo 会等整段对话停下来，拿最后一个回答。
- `/stop` 用的是应用的内部接口，应用更新后可能失效。不能确定已经停下时，`/show` 的最后一行会写明，这时在应用里看一下，没停就在那里停。`/stop` 之后不能再 `/send`，对话还在应用里。
- 应用重启时，做到一半的任务由应用自己接着做。paihuo 最多等不到一分钟，等不到就把这一轮记为失败；之后可以再 `/send`。

## 更新、关掉、删除

- 更新：再做一次第 1 步，然后在 Plugins > Installed 里关掉再打开。
- 关掉：⋮ > Disable。
- 删除：⋮ > Uninstall，再删掉 `a2a-targets.json` 里的那一项。密钥、日志和 `agentapi` 的记录在 `~/.gemini/antigravity/sidecar_data/paihuo`，也可以删掉。应用里的对话不受影响。

## 安全

- 它只监听 `127.0.0.1:18977`，每个请求都要带密钥。密钥是它自己生成的，权限 `0600`。以你的身份运行的程序能读到这个文件；网页和这台电脑的其他用户不能。
- 应用没开时，这台电脑上的任何程序，包括其他用户的，都能先占住这个端口。之后派的任务，文字和密钥都会到它那里。如果还有别人用这台电脑，只在应用开着、日志里没有说端口被占用时派任务。要换密钥，删掉 `~/.gemini/antigravity/sidecar_data/paihuo/a2a/data/token`，再把插件关掉重开。
- 应用本机接口的令牌不离开这个小程序，只有应用自己的 `agentapi` 会用到。
- 任务文字会短暂出现在进程列表里，这台电脑的其他用户那时能看到。应用自己还会把 `agentapi` 的调用记在 `~/.gemini/antigravity/sidecar_data/paihuo/a2a/events/`，里面可能有任务文字。
- 端口被占用时，日志里会写。换端口要同时改 `sidecars/a2a/sidecar.json` 和 `a2a-targets.json`；更新插件后要再改一次。

## 不行的时候

| 看到什么 | 怎么办 |
| --- | --- |
| `cannot connect` | 应用没开，或者插件没有打开 |
| `token_file cannot be read`、`auth rejected (HTTP 401)` | `token_file` 的路径不对，或者插件还没有运行过 |
| `...; nothing was started` | 应用和插件对不上，任务没有派出去 |
| `look in the app before you ...` | 任务可能已经开始，先在应用里看，不要直接再派一次 |
| `Antigravity is ... without a final answer`、`... may still be running in the app` | 可能在等你，也可能还在做：在应用里看 |

日志在 `~/.gemini/antigravity/sidecar_data/paihuo/a2a/logs/`，里面只有状态，没有任务内容。

---

# Tasks of paihuo in the Antigravity app

This is a plugin for Antigravity. With it, tasks for `a2a:antigravity` appear in the Antigravity app, and paihuo can follow a task, get the answer, go on and stop it. Tested with stand-ins only, not yet with the real app.

## Install

You need the Antigravity app on macOS or Linux (2.35.1 or later), signed in, and `python3` (3.9 or later).

1. Copy the plugin. If paihuo is not in `~/.paihuo`, use its folder instead:

   ```bash
   mkdir -p ~/.gemini/config/plugins/paihuo
   cp -R ~/.paihuo/examples/antigravity/. ~/.gemini/config/plugins/paihuo/
   ```

2. Open Plugins > Installed in the app (older versions call Plugins Customizations). paihuo should be there. If not, wait half a minute; if it is still missing, restart the app. If it says Disabled, choose Enable under ⋮. If its Automations tab has a switch, turn that on too.
3. Add this entry inside the brackets of `a2a-targets.json`. paihuo needs no restart:

   ```json
   [
     {"name": "antigravity", "url": "http://127.0.0.1:18977/",
      "token_file": "~/.gemini/antigravity/sidecar_data/paihuo/a2a/data/token", "timeout": 1800}
   ]
   ```

4. Try it, then ask `/wait` and `/show` with the `sid` that comes back, as with any other target:

   ```bash
   KEY=$(cat ~/.paihuo/api-key.txt)
   curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"target": "a2a:antigravity", "text": "Say hello.", "report": true}' http://127.0.0.1:8977/start
   ```

## Use

- The app has to be open.
- All tasks run in the project that the app makes for paihuo. To let them read or change a folder, add the folder to this project in the app and name it in the task. The permissions are in the settings of this project too. `folder` and `model` of `/start` have no effect.
- Answer permission questions in the app. paihuo never agrees for you, and `/pending` does not list them. The time until you answer counts towards `timeout`.
- `/send` goes on in the same conversation; the app shows it as a system message. It fails while the conversation is busy, so send it when the turn is over.
- If you write into the conversation yourself during a task, paihuo waits until the conversation is at rest and takes the last answer.
- `/stop` uses an internal interface of the app and may fail after an update. If it is not certain that the task stopped, the last line of `/show` says so; then look in the app, and stop it there if it still runs. After `/stop` there is no `/send`; the conversation stays in the app.
- If the app restarts, it goes on with an unfinished task by itself. paihuo waits less than a minute for it, then the turn counts as failed; you can `/send` again afterwards.

## Update, turn off, remove

- Update: do step 1 again, then turn the plugin off and on under Plugins > Installed.
- Turn off: ⋮ > Disable.
- Remove: ⋮ > Uninstall, then take the entry out of `a2a-targets.json`. The key, the logs and the records of `agentapi` are in `~/.gemini/antigravity/sidecar_data/paihuo`; you can delete that folder too. The conversations in the app stay.

## Security

- It listens on `127.0.0.1:18977` only, and every request needs a key. It makes the key itself, with mode `0600`. Programs that run as you can read this file; web pages and other users of the computer cannot.
- While the app is closed, any program on this computer, also one of another user, can take this port first. It then gets the text and the key of the tasks that you send. If other people use this computer too, send tasks only while the app is open and the log does not say that the port is taken. For a new key, delete `~/.gemini/antigravity/sidecar_data/paihuo/a2a/data/token`, then turn the plugin off and on.
- The token of the app's local interface stays in this program; only the app's own `agentapi` uses it too.
- The text of a task is in the process list for a moment, where other users of the computer can see it. The app itself also keeps records of the `agentapi` calls in `~/.gemini/antigravity/sidecar_data/paihuo/a2a/events/`; they may hold the text of tasks.
- If the port is taken, the log says so. To use another one, change both `sidecars/a2a/sidecar.json` and `a2a-targets.json`, and the first one again after an update.

## If it does not work

| What you see | What it means |
| --- | --- |
| `cannot connect` | the app is not open, or the plugin is off |
| `token_file cannot be read`, `auth rejected (HTTP 401)` | the path in `token_file` is wrong, or the plugin has never run |
| `...; nothing was started` | the app and the plugin do not fit; the task was not sent |
| `look in the app before you ...` | the task may have begun: look in the app before you send it again |
| `Antigravity is ... without a final answer`, `... may still be running in the app` | it may be waiting for you, or still be at work: look in the app |

The log is in `~/.gemini/antigravity/sidecar_data/paihuo/a2a/logs/`. It has states only, no text of a task.
