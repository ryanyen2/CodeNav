/**
 * Runs a codoc command as a task: arguments go as a list, so no shell quoting, and the terminal
 * stays open after exit (one from `createTerminal({ shellPath })` closes with its process).
 */
import * as vscode from 'vscode';

export function runInTerminal(codoc: string, name: string, args: string[], cwd: string): Thenable<vscode.TaskExecution> {
    const task = new vscode.Task({ type: 'codoc', command: name }, vscode.TaskScope.Workspace, name, 'codoc',
        new vscode.ProcessExecution(codoc, args, { cwd }));
    task.presentationOptions = { close: false };
    return vscode.tasks.executeTask(task);
}
