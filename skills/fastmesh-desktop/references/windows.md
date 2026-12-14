# Windows
`windows` list, `window_action` focus/minimize/maximize/restore,
`window_close` = WM_CLOSE not kill. Pass expected_pid/process to
guard HWND reuse. Elevated foreground window blocks input (UIPI):
ask owner to minimize it.
