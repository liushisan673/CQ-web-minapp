/**
 * 模板卡片交互回调的卡片状态更新（纯逻辑，移植自插件层 template-card-manager.ts）。
 *
 * 用户点击模板卡片按钮/选项后，企微推送 template_card_event（含 task_id 与选中项）。
 * 服务端取回缓存的原始卡片，禁用交互控件、回填选中态、按钮文案改"已提交"，
 * 再通过 SDK updateTemplateCard 在事件后 5 秒内刷新卡片 UI。
 */

/** template_card_event 回调载荷（对齐插件层 MessageBody.event.template_card_event） */
export type TemplateCardEvent = {
  task_id?: string;
  card_type?: string;
  selected_items?: {
    selected_item?: Array<{
      question_key?: string;
      option_ids?: { option_id?: string[] };
    }>;
  };
};

/** question_key -> 选中的 option_id 列表 */
export function buildSelectedOptionMap(cardEvent?: TemplateCardEvent): Map<string, string[]> {
  const selectedMap = new Map<string, string[]>();
  const selectedItems = cardEvent?.selected_items?.selected_item ?? [];
  for (const item of selectedItems) {
    const questionKey = item.question_key?.trim();
    if (!questionKey) continue;
    const optionIds = item.option_ids?.option_id?.filter(Boolean) ?? [];
    selectedMap.set(questionKey, optionIds);
  }
  return selectedMap;
}

/** 深拷贝卡片，应用事件状态；不修改传入对象 */
export function applyBotCardEventState(
  card: Record<string, unknown>,
  cardEvent?: TemplateCardEvent,
): Record<string, unknown> {
  const next = JSON.parse(JSON.stringify(card)) as Record<string, unknown>;
  const selectedMap = buildSelectedOptionMap(cardEvent);

  if (cardEvent?.task_id) {
    next.task_id = cardEvent.task_id;
  }
  if (cardEvent?.card_type) {
    next.card_type = cardEvent.card_type;
  }

  const submitButton = next.submit_button as { text?: string } | undefined;
  if (submitButton?.text) {
    submitButton.text = "已提交";
  }

  const checkbox = next.checkbox as
    | {
        question_key?: string;
        disable?: boolean;
        option_list?: Array<{ id?: string; is_checked?: boolean }>;
      }
    | undefined;
  if (checkbox?.question_key) {
    const selectedIds = selectedMap.get(checkbox.question_key) ?? [];
    checkbox.disable = true;
    if (Array.isArray(checkbox.option_list)) {
      checkbox.option_list = checkbox.option_list.map((option) => ({
        ...option,
        is_checked: selectedIds.includes(option.id ?? ""),
      }));
    }
  }

  if (Array.isArray(next.select_list)) {
    next.select_list = (next.select_list as Array<Record<string, unknown>>).map((selection) => {
      const questionKey = typeof selection.question_key === "string" ? selection.question_key : "";
      const selectedIds = selectedMap.get(questionKey) ?? [];
      const selectedId = typeof selection.selected_id === "string" ? selection.selected_id : undefined;
      return {
        ...selection,
        disable: true,
        selected_id: selectedIds[0] ?? selectedId,
      };
    });
  }

  const buttonSelection = next.button_selection as
    | { question_key?: string; disable?: boolean; selected_id?: string }
    | undefined;
  if (buttonSelection?.question_key) {
    const selectedIds = selectedMap.get(buttonSelection.question_key) ?? [];
    buttonSelection.disable = true;
    if (selectedIds[0]) {
      buttonSelection.selected_id = selectedIds[0];
    }
  }

  return next;
}
