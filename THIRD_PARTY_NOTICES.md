# 第三方组件与许可证声明

本仓库在 `app/campus/cnki.py` 中改写并复用了以下开源项目的实现思路与代码片段，
按其许可证要求保留如下声明。

## ShZhao27208/Aut_Sci_Write

- 仓库地址：https://github.com/ShZhao27208/Aut_Sci_Write
- 复用文件：`skills/sci-download/cnki_download.py`
- 许可证：MIT License
- 复用范围：知网检索接口的请求参数结构、检索结果页与详情页的解析思路、
  下载链接的查找优先级、下载文件的魔数校验逻辑
- 改动说明：同步 requests 实现改为 httpx 异步实现；结果映射为本项目
  `PaperRecord` 模型；增加单页上限、拦截检测、路径越界防护等约束

MIT License 原文：

```
MIT License

Copyright (c) 2026 Shuo Zhao

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 仅参考事实、未复用代码

以下项目仅用于交叉验证知网页面结构与选择器的事实，**未复制其代码**：

- l0o0/translators_CN（AGPL-3.0）：仅参考其公开的选择器命名与页面结构事实。
  因其许可证具有传染性，本仓库未复制其中任何代码片段。
- ganzhi-black/humanities-thesis-skill：仅用于确认 `kns8s/brief/grid`
  检索接口在当前版本仍然有效。

## 使用约束

`app/campus/` 下的功能依赖使用者本人合法获得的校园网机构授权或知网个人订阅。
本仓库不包含任何付费墙绕过、访问控制规避或验证码自动识别机制；
遇到需要登录或人机验证的情况，一律交还给使用者在可见的浏览器中自行完成。
