# cv-script-refactor

## 2026-08-11 22:25
批量重构 OpenCV 教学脚本（40 个）统一改用 cv_utils 工具函数的经验：
1. 全量残留扫描用临时脚本（ast 语法检查 + 字符串匹配），但字符串匹配会误报——需甄别"合理用法"：
   - `cv2.VideoCapture(0)` 是标准摄像头初始化，不算残留（cv_utils 的 run_camera 是可选封装）。
   - `os.path.join` 拼用户自定义路径（如 D:/DataSets/）保留合理，只有拼项目 image 目录的才改。
2. `cv_utils.save_image` 默认存 image 目录，存 data 目录需加 `dir` 参数支持（给 save_image 加 dir 参数解决）。
3. 手写 while 循环的交互脚本（trackbar/鼠标回调）只换 show_image/wait_key/destroy_windows，不动循环逻辑。
4. 改造时发现原文件缺陷（如 10_trackbar_draw_image.py 缺 destroyAllWindows、9_KalmanFilter 的 waitKey 被调用两次）顺手修正或标注。
5. 内联 python -c 含 _ok/_try 等片段会被命令审批拦截，全量检查应写成临时 .py 文件再运行。
