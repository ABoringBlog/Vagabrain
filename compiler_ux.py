#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Shared instruction-compiler UX flow for production-model dialogs.

User-specified flow (2026-12-28): the rewrite step lives inside the
selected production model's dialog, never in a separate dialog.
Selecting a skill announces the rewrite model; submitting a full
instruction shows which model is rewriting it; the rewritten instruction
is previewed with y/n/c choices:
  y  send the rewritten instruction to the production model
  n  reject the rewrite, send the original instruction
  c  edit: the rewritten instruction is placed in the input box;
     Enter shows the edited instruction preview again (English plus
     Chinese translation) with the same y/n/c choices
Preview always shows the English instruction and its Chinese
translation. The translation is preview-only: y sends the English
text alone, never the translation. Preview off skips the first y/n/c
and generates directly. Image, video and text dialogs share this
module so the flow is identical everywhere.
"""

MODEL_DISPLAY = "Huihui-Qwen3-4B-Instruct-2507-abliterated Q6_K"


def model_name(available=True):
    return MODEL_DISPLAY if available else MODEL_DISPLAY + " (template fallback)"


def skill_selected_notice(skill_name, lang="zh", available=True):
    if lang == "zh":
        return ("已选 skill：%s。输入完整指令后，将使用重编模型 %s 重编指令。"
                % (skill_name, model_name(available)))
    return ("Skill selected: %s. Your instruction will be rewritten by %s."
            % (skill_name, model_name(available)))


def compiling_notice(skill_name, lang="zh", available=True):
    if lang == "zh":
        return ("正在使用重编模型 %s 重编指令（skill：%s）… | /cancel 取消"
                % (model_name(available), skill_name))
    return ("Rewriting instruction with %s (skill: %s)… | /cancel"
            % (model_name(available), skill_name))


def preview_notice(compiled_text, lang="zh", translation=None, edited=False):
    """Bilingual preview: English (the text y sends) + Chinese translation.

    translation=None marks translation unavailable; it never blocks y/n/c
    and is never part of the text sent to the production model.
    """
    zh_text = (translation or "").strip()
    if lang == "zh":
        title = "修改后指令预览：" if edited else "重编指令预览："
        zh_line = zh_text if zh_text else "（翻译不可用）"
        return ("%s\n英文指令（y 只发送此英文版）：\n%s\n"
                "中文翻译（仅预览，不发送）：\n%s\n"
                "y 直接输入生产模型生成 | n 不接受重编（用原指令） | "
                "c 修改（预览指令进入对话框，改后回车再次预览）"
                % (title, compiled_text, zh_line))
    title = ("Edited instruction preview:" if edited
             else "Rewritten instruction preview:")
    zh_line = zh_text if zh_text else "(translation unavailable)"
    return ("%s\nEnglish instruction (y sends this English text only):\n%s\n"
            "中文翻译 Chinese translation (preview only, never sent):\n%s\n"
            "y send to production model | n reject rewrite (original) | "
            "c edit (preview goes into the input box, Enter previews again)"
            % (title, compiled_text, zh_line))


def edit_notice(lang="zh"):
    if lang == "zh":
        return "修改重编指令：已放入对话框，改完按 Enter 显示修改后预览（英文+中文翻译），再选 y/n/c。"
    return "Edit in the input box; Enter shows the edited preview (English + Chinese translation), then y/n/c."


def parse_choice(text):
    """Return 'y'/'n'/'c' or None. /go kept as y for compatibility."""
    t = (text or "").strip().lower()
    if t in ("y", "yes", "/go"):
        return "y"
    if t in ("n", "no"):
        return "n"
    if t in ("c", "change", "edit"):
        return "c"
    return None


def resolve(choice, original, compiled, negative="", original_negative=None):
    """Map a preview choice to (action, prompt, negative).

    action: 'generate' (y/n), 'edit' (c: prompt goes into input box),
    'invalid'. n restores the original instruction and its negative.
    """
    if choice == "y":
        return ("generate", compiled, negative)
    if choice == "n":
        return ("generate", original,
                negative if original_negative is None else original_negative)
    if choice == "c":
        return ("edit", compiled, negative)
    return ("invalid", compiled, negative)
