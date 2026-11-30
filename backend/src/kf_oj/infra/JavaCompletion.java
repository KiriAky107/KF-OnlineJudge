import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ErroneousTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.Trees;
import java.io.IOException;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.TypeElement;
import javax.lang.model.type.DeclaredType;
import javax.lang.model.type.TypeKind;
import javax.lang.model.type.TypeVariable;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

final class JavaCompletion {
    private static final String MARKER = "__kf_member_at_cursor__";

    public static void main(String[] args) throws IOException {
        String warmup = "import java.util.ArrayList; class Main { void run() { "
                + "var values = new ArrayList<Integer>(); values.ad; } }";
        analyze(warmup, warmup.indexOf("values.ad") + "values.ad".length());
        System.out.println("ready");
        System.out.flush();
        String input = new String(System.in.readAllBytes(), StandardCharsets.UTF_8);
        if (input.isEmpty()) {
            return;
        }
        int newline = input.indexOf('\n');
        int cursor = Integer.parseInt(input.substring(0, newline));
        String source = input.substring(newline + 1);
        analyze(source, cursor).entrySet().stream().limit(40)
                .forEach(entry -> System.out.println(entry.getKey() + "\t" + entry.getValue()));
    }

    private static Map<String, String> analyze(String source, int cursor) throws IOException {
        int start = cursor;
        while (start > 0 && Character.isJavaIdentifierPart(source.charAt(start - 1))) {
            start--;
        }
        int dot = start - 1;
        while (dot >= 0 && Character.isWhitespace(source.charAt(dot))) {
            dot--;
        }
        if (dot < 0 || source.charAt(dot) != '.') {
            return Map.of();
        }
        int end = cursor;
        while (end < source.length() && Character.isJavaIdentifierPart(source.charAt(end))) {
            end++;
        }
        String tail = source.substring(end);
        String call = tail.stripLeading().startsWith("(") ? "" : "()";
        String draft = source.substring(0, start) + MARKER + call + tail;
        return complete(draft, start + MARKER.length(), source.substring(start, cursor));
    }

    private static Map<String, String> complete(String source, int markerEnd, String prefix)
            throws IOException {
        var compiler = ToolProvider.getSystemJavaCompiler();
        var candidates = new TreeMap<String, String>();
        try (var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            files.setLocation(StandardLocation.CLASS_PATH, List.of());
            files.setLocation(StandardLocation.SOURCE_PATH, List.of());
            var draft = new SimpleJavaFileObject(URI.create("string:///Main.java"),
                    JavaFileObject.Kind.SOURCE) {
                @Override
                public CharSequence getCharContent(boolean ignoreEncodingErrors) {
                    return source;
                }
            };
            var task = (JavacTask) compiler.getTask(null, files, diagnostic -> {},
                    List.of("--release", "21", "-proc:none", "-implicit:none"), null, List.of(draft));
            var units = task.parse();
            task.analyze();
            var trees = Trees.instance(task);
            for (CompilationUnitTree unit : units) {
                new TreePathScanner<Void, Void>() {
                    @Override
                    public Void visitErroneous(ErroneousTree node, Void unused) {
                        return scan(node.getErrorTrees(), unused);
                    }

                    @Override
                    public Void visitMemberSelect(MemberSelectTree node, Void unused) {
                        if (node.getIdentifier().contentEquals(MARKER)
                                && trees.getSourcePositions().getEndPosition(unit, node) == markerEnd) {
                            addMembers(node);
                        }
                        return super.visitMemberSelect(node, unused);
                    }

                    private void addMembers(MemberSelectTree node) {
                        var receiver = new TreePath(getCurrentPath(), node.getExpression());
                        var mirror = trees.getTypeMirror(receiver);
                        if (mirror instanceof TypeVariable typeVariable) {
                            mirror = typeVariable.getUpperBound();
                        }
                        if (mirror != null && mirror.getKind() == TypeKind.ARRAY) {
                            add("length", "field");
                            add("clone", "method");
                        }
                        if (!(mirror instanceof DeclaredType declared)
                                || mirror.getKind() != TypeKind.DECLARED
                                || !(declared.asElement() instanceof TypeElement type)) {
                            return;
                        }
                        var scope = trees.getScope(getCurrentPath());
                        boolean typeReceiver = trees.getElement(receiver) instanceof TypeElement;
                        for (var member : task.getElements().getAllMembers(type)) {
                            if (typeReceiver && !member.getModifiers().contains(Modifier.STATIC)
                                    && !member.getKind().isClass()
                                    && !member.getKind().isInterface()) {
                                continue;
                            }
                            if (trees.isAccessible(scope, member, declared)) {
                                String kind = switch (member.getKind()) {
                                    case METHOD -> "method";
                                    case FIELD -> "field";
                                    case ENUM_CONSTANT -> "enum";
                                    case CLASS, RECORD, INTERFACE, ENUM, ANNOTATION_TYPE -> "type";
                                    default -> null;
                                };
                                if (kind != null) {
                                    add(member.getSimpleName().toString(), kind);
                                }
                            }
                        }
                    }

                    private void add(String name, String kind) {
                        if (name.startsWith(prefix) && !name.equals(MARKER)
                                && name.matches("[A-Za-z_][A-Za-z_0-9]{0,127}")) {
                            candidates.putIfAbsent(name, kind);
                        }
                    }
                }.scan(unit, null);
            }
        }
        return candidates;
    }
}
