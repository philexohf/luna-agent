import { Modal, type ModalProps } from 'antd'

/** 确认弹窗原语（AntD 区，v2.16）：审批/删除/二次确认统一走这里，
 *  promise 化接口，调用方一行代码拿用户决策。 */
export function confirmDialog(opts: {
  title: string
  content: string
  okText?: string
  cancelText?: string
  danger?: boolean
}): Promise<boolean> {
  return new Promise((resolve) => {
    Modal.confirm({
      title: opts.title,
      content: opts.content,
      okText: opts.okText ?? '确定',
      cancelText: opts.cancelText ?? '取消',
      okButtonProps: opts.danger ? { danger: true } : undefined,
      centered: true,
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
    })
  })
}

export function ConfirmModal(props: ModalProps) {
  return <Modal centered {...props} />
}
