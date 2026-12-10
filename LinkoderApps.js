function options(entries, current, filter) {
  var fixed = [{ value: "", label: "System default" }, { value: "command", label: "Custom command" }];
  var apps = [];
  var found = false;
  var needle = String(filter || "").toLowerCase().trim();
  for (var i = 0; i < entries.length; i++) {
    var app = entries[i];
    if (!app || app.noDisplay || !app.id) continue;
    var value = "app:" + app.id;
    var label = String(app.name || app.id);
    if (current === value) found = true;
    else if (needle && (label + " " + app.id).toLowerCase().indexOf(needle) < 0) continue;
    apps.push({ value: value, label: label });
  }
  apps.sort(function (a, b) { return a.label.localeCompare(b.label) || a.value.localeCompare(b.value); });
  if (current && current !== "command" && !found)
    fixed.push({ value: current, label: "Unavailable: " + current.replace(/^app:/, "") });
  return fixed.concat(apps);
}

function open(url, choice, command, lookup, openDefault, launch, model) {
  if (!choice) {
    openDefault(url);
    return "";
  }
  if (choice === "command") {
    var args = model.tokenizeCommand(command);
    if (!args.length || !args[0]) return "Set a custom command in Settings > Linkoder";
    launch({ command: args.concat([url]) });
    return "";
  }
  var app = choice.indexOf("app:") === 0 ? lookup(choice.slice(4)) : null;
  if (!app || !app.command || !app.command.length)
    return "Application unavailable. Choose another in Settings > Linkoder";
  for (var i = 0; i < app.command.length; i++)
    if (model.isShellScriptArg(app.command, i) && /%[uUfF]/.test(app.command[i]))
      return "This launcher embeds the URL in shell code. Set its executable as a custom command in Settings > Linkoder";
  var argv = model.expandFieldCodes(app.command, url);
  if (!argv.length) return "The selected application has no launch command";
  var spec = { command: app.runInTerminal ? ["xdg-terminal-exec"].concat(argv) : argv };
  if (app.workingDirectory) spec.workingDirectory = String(app.workingDirectory);
  launch(spec);
  return "";
}
