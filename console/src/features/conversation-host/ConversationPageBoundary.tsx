import { Component, type ReactNode } from "react";
import { resetFailedLazyImports } from "../../utils/lazyWithRetry";

interface Props {
  identity: string;
  children: ReactNode;
  fallback(retry: () => void): ReactNode;
}

/** Keep the version controls mounted even if the selected page cannot render. */
export class ConversationPageBoundary extends Component<Props> {
  state = { failed: false, identity: this.props.identity };

  static getDerivedStateFromProps(props: Props, state: { identity: string }) {
    // Do not key the live page by chatId: a draft can adopt its new ID.
    return props.identity === state.identity
      ? null
      : { identity: props.identity, failed: false };
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    if (error && typeof error === "object") resetFailedLazyImports(error);
  }

  render() {
    return this.state.failed
      ? this.props.fallback(() => this.setState({ failed: false }))
      : this.props.children;
  }
}
