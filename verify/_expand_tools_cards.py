#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共用辅助：进入「系统工具」标签后，把需要测试的卡片**展开**。

★ 为什么需要（v1.2.44）：
   系统工具页的卡片改为**默认收起**（data-card-default-folded="1"）
   ⇒ 卡片体（.body）是 display:none
   ⇒ 体内元素的 offsetWidth/offsetHeight 全为 0、getClientRects() 为空
   ⇒ Playwright 的 `is_visible()` / `click()` 会判定「不可见」而超时或假阴性。

   ⇒ 凡是要点卡片体内按钮、或断言体内元素可见性的探针，
     都必须在测试前把对应卡片展开（等价于「用户点开卡片」）。

用法：
    from _expand_tools_cards import expand_tools_cards
    expand_tools_cards(page, ["#fnmCard"])       # 默认等待 500ms
"""
import os
import sys

# 允许 verify/ 下的探针直接 import 本模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 各探针关注的卡片 → 统一在这里登记，改一处即可
TOOLS_CARDS = {
    "docker": "#toolsDockerCard",
    "cleanup": "#cleanupCard",
    "fnm": "#fnmCard",
}


def expand_tools_cards(page, cards=None, wait=500):
    """把指定卡片从收起态展开（已展开则不动）。

    :param page: playwright Page
    :param cards: 卡片选择器列表，如 ["#fnmCard"]；None ⇒ 展开全部三张
    :param wait:  展开后等待毫秒数（等 CSS 布局稳定）
    """
    sels = cards if cards is not None else list(TOOLS_CARDS.values())
    page.evaluate("""(sels) => {
        sels.forEach(s => {
            const c = document.querySelector(s);
            if (c && c.classList.contains('folded')) {
                const b = c.querySelector('[data-card-fold]');
                if (b) b.click();
            }
        });
    }""", sels)
    if wait:
        page.wait_for_timeout(wait)
