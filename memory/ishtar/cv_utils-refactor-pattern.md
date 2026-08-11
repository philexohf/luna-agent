# cv_utils-refactor-pattern

## 2026-08-11 22:16
OpenCV 教学脚本批量重构的成熟改造模式：
1. 路径定位：裸 `cv2.imread(os.path.join(path, 'x.jpg'))` → `cv_utils.load_or_fail("x.jpg")`（自动带错误处理+友好退出）。
2. 多图对比（np.hstack 拼大图 + plt.imshow）：改用 `cv_utils.show_plt(imgs_dict, figsize=...)`，把每张图作为独立子图并自动标注标题，比拼大图更清晰。
3. 单图/多窗口显示：`cv_utils.show_image` / `cv_utils.show_images({"窗口名": img})`。
4. 保存：`cv_utils.save_image("name.jpg", img)`。
5. 收尾：`cv_utils.wait_key(0)` + `cv_utils.destroy_windows()`。
6. 交互类脚本（滑条 createTrackbar）：滑条必须绑定 cv2.namedWindow 创建的窗口，核心交互保留原生 API，只把 imread/imshow/waitKey 换成 cv_utils 版本。注意滑条窗口名要和 show_image 的窗口名一致。
7. 顺手清理被注释掉的死代码块。
8. 语法检查用 `python -c "import ast; ast.parse(...)"`，不要用 py_compile（可能被拦截）。
9. 踩坑：edit 调用偶发漏传 path 参数，提交前务必检查参数完整性。
