import { Table, type TableProps } from 'antd'

/** 后台表格原语（AntD 区，v2.16）：AntD Table 开箱即用 + tailwind 局部微调。
 *  AntD 组件样式调整只发生在这类封装内部，业务代码不直接碰两套体系。 */
export function AdminTable<T extends object>(props: TableProps<T>) {
  return (
    <Table<T>
      size="small"
      className="rounded-lg overflow-hidden"
      pagination={{ pageSize: 10, showSizeChanger: false }}
      {...props}
    />
  )
}
