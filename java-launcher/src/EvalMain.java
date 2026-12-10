import java.io.*;
import java.nio.charset.StandardCharsets;

/**
 * Evaluation entry point: java -jar my-agent.jar --eval-session
 * Starts ONE CulinaryMind Python agent session and relays the KUMA JSON-line protocol
 * (stdin request -> stdout response) unchanged. Python-side stdout carries JSON lines only;
 * diagnostics go to stderr. EOF on stdin closes the Python session.
 * KUMA_*, DEFUZEX_* and OTEL_* variables are never forwarded to the Python process.
 */
public final class EvalMain {
    public static void main(String[] args) throws Exception {
        if (args.length != 1 || !args[0].equals("--eval-session")) {
            System.err.println("usage: java -jar my-agent.jar --eval-session");
            System.exit(2);
        }
        String python = System.getenv().getOrDefault("CULINARY_PYTHON", "python3");
        String home = System.getenv().getOrDefault("CULINARY_HOME", ".");
        ProcessBuilder pb = new ProcessBuilder(python, "-m", "culinarymind.eval_session", "--eval-session");
        pb.directory(new File(home));
        pb.environment().keySet().removeIf(k -> k.startsWith("KUMA_") || k.startsWith("DEFUZEX_") || k.startsWith("OTEL_"));
        pb.redirectError(ProcessBuilder.Redirect.INHERIT);
        Process child = pb.start();

        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        BufferedWriter toChild = new BufferedWriter(new OutputStreamWriter(child.getOutputStream(), StandardCharsets.UTF_8));
        BufferedReader fromChild = new BufferedReader(new InputStreamReader(child.getInputStream(), StandardCharsets.UTF_8));
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");

        String line;
        while ((line = in.readLine()) != null) {
            if (line.isBlank()) continue;
            toChild.write(line); toChild.newLine(); toChild.flush();
            String reply = fromChild.readLine();
            if (reply == null) { System.err.println("Python agent exited early"); System.exit(1); }
            out.println(reply); out.flush();
        }
        toChild.close();                       // EOF -> Python session ends
        int code = child.waitFor();
        if (code != 0) { System.err.println("Python agent exit code " + code); System.exit(1); }
    }
}
