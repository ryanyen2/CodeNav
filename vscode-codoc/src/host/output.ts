/** The one "codoc" output channel: `createOutputChannel` twice with one name makes two channels. */
import * as vscode from 'vscode';

let channel: vscode.OutputChannel | undefined;

export function output(): vscode.OutputChannel {
    return (channel ??= vscode.window.createOutputChannel('codoc'));
}
