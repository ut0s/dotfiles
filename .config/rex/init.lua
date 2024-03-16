-- Rex configuration
-- Send Tab/Enter for Ctrl-i/m so terminal Emacs receives TAB (\x09) and RET (\x0d)
rex.bind("ctrl+i", "pane.send_key", { key = "tab" })
rex.bind("ctrl+m", "pane.send_key", { key = "enter" })
rex.bind("f2", "client.tab.rename")
