// A page customers open: it keeps its own text sizes (see globals.css, "Type scale").
export default function Layout({ children }: { children: React.ReactNode }) {
    return <div className="type-default">{children}</div>;
}
