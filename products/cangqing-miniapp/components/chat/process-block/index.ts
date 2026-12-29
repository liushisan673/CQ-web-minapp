export interface ProcessBlockItem {
  id?: string;
  label: string;
  detail?: string;
}

Component({
  options: {
    styleIsolation: 'apply-shared',
  },
  properties: {
    summary: {
      type: String,
      value: '处理过程',
    },
    items: {
      type: Array,
      value: [] as ProcessBlockItem[],
    },
    collapsed: {
      type: Boolean,
      value: true,
    },
  },
  data: {
    expanded: false,
  },
  observers: {
    collapsed(value: boolean) {
      this.setData({ expanded: !value });
    },
  },
  methods: {
    handleToggle() {
      this.setData({ expanded: !this.data.expanded });
    },
  },
});
