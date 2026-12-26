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

## What it cannot do yet

- It starts no agent. `/start`, `/send`, `/stop`, `/wait`, `/mcp` and `/a2a` answer `501`.
- Vibe Island, plugins, other machines (`nodes.json`) and the experimental bridges count as not set up, also if they are.
- It has no command of its own. That of the Python version works with it: `status`, `targets`, `sessions` and `show`. But of a session that is longer than one page, `show` gives only the last page and says that it is still running, also if it is over: it asks `/wait` for that.
- With `nohup` it still ends with its terminal.
- Windows is refused.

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

### 还不能做什么

- 不会启动任何 agent。`/start`、`/send`、`/stop`、`/wait`、`/mcp`、`/a2a` 一律回答 `501`。
- Vibe Island、插件、其他机器（`nodes.json`）和实验性桥接都算作没有配置，即使配了也一样。
- 没有自己的命令行。Python 版的命令可以配合它用：`status`、`targets`、`sessions` 和 `show`。但会话内容超过一页时，`show` 只给最后一页，还会说它在做，哪怕早就做完了：这一点它要问 `/wait`。
- 用 `nohup` 启动，终端关掉时它还是会退出。
- 不支持 Windows，会直接拒绝启动。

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
