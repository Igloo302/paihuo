# paihuo

**English** | [中文](#中文)

**It is not finished, so please do not use it for your work yet.** This is the next version of [paihuo](https://github.com/Igloo302/paihuo): one local server that hands out tasks to the coding agents on your computer, and gives you back their conclusions. It cannot do everything yet, and it has no command `paihuo` of its own. What it can do and what is missing is in [ts/README.md](https://github.com/Igloo302/paihuo/blob/main/ts/README.md). The version to use today, and how to install it, is on the [main page](https://github.com/Igloo302/paihuo).

If you have paihuo already and want to try this server with it, run `paihuo server ts <this archive>`. `paihuo server python` goes back.

## Try it

Give it a new folder and a port of its own, then it stays away from a paihuo that you already have. It writes a key and its records into that folder.

```bash
mkdir /tmp/paihuo-new
# from the archive, with the Node that is in it; in this folder:
PAIHUO_PORT=18977 ./node paihuo.mjs /tmp/paihuo-new
# from npm, with your own Node, 22.18 or newer:
PAIHUO_PORT=18977 node paihuo.mjs /tmp/paihuo-new
```

It runs on macOS and Linux, and it opens a port on `127.0.0.1` only. Everything it does is in the one file `paihuo.mjs`, which you can read. The examples need Python 3.

## Plugins

How to write one: [docs/plugins.md](docs/plugins.md).

## Licence

MIT, see `LICENSE`. In the archives there is also an unchanged Node.js; its licence, with those of its parts, is `LICENSE.node`.

---

## 中文

**还没写完，请先不要用它干活。** 这是 [paihuo](https://github.com/Igloo302/paihuo) 的下一个版本：一个只在本机运行的服务，把任务派给你电脑上的各个编程 agent，再把结论交回来。它还不是什么都能做，也没有自己的 `paihuo` 命令。能做什么、缺什么，见 [ts/README.md](https://github.com/Igloo302/paihuo/blob/main/ts/README.md)。现在该用哪个版本、怎么安装，见[项目主页](https://github.com/Igloo302/paihuo)。

已经装了 paihuo，想用它试试这个服务，就运行 `paihuo server ts <这个压缩包>`；`paihuo server python` 换回去。

### 试一试

给它一个新目录和单独的端口，就不会碰到你已经在用的 paihuo。它会在那个目录里写下一把密钥和自己的记录。

```bash
mkdir /tmp/paihuo-new
# 下载的压缩包：用里面自带的 Node，在这个目录里运行
PAIHUO_PORT=18977 ./node paihuo.mjs /tmp/paihuo-new
# npm 包：用你自己的 Node，22.18 或更新
PAIHUO_PORT=18977 node paihuo.mjs /tmp/paihuo-new
```

支持 macOS 和 Linux，只在 `127.0.0.1` 上开端口。它做的一切都在 `paihuo.mjs` 这一个文件里，可以直接打开看。示例需要 Python 3。

### 插件

怎么写：见 [docs/plugins.md](docs/plugins.md)。

### 许可证

MIT，见 `LICENSE`。压缩包里还有一份原样的 Node.js，它和它各部分的许可证在 `LICENSE.node`。
