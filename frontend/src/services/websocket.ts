import { ICell } from '../types/notebook';

type MessageType =
  | 'message'
  | 'notebook_update'
  | 'user_input'
  | 'start_processing'
  | 'save_notebook'
  | 'notebook_opened'
  | 'notebook_updated'
  | 'propose_changes';

interface Message {
  type: MessageType;

  agent?: string;
  content?: string;
  timestamp?: string;
  waiting_input?: boolean;

  notebook_path?: string;
  cells?: ICell[];
  filename?: string;

  // ---- Preferred fields (match backend unified_server.py) ----
  message?: string;
  selected_cells?: string;
  path?: string | null;

  // ---- Legacy/alternate fields (kept optional for compatibility) ----
  selected_cells_content?: string;
  user_message?: string;
}

function getWebSocketUrl(): string {
  // Allow override (useful if frontend served separately)
  const envUrl = (process.env.REACT_APP_WS_URL || '').trim();
  if (envUrl) return envUrl;

  // Default: same host as the current page
  const isHttps = window.location.protocol === 'https:';
  const protocol = isHttps ? 'wss' : 'ws';
  return `${protocol}://${window.location.host}/ws`;
}

export class WebSocketService {
  private ws: WebSocket | null = null;
  private messageHandlers: ((message: unknown) => void)[] = [];
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private reconnectDelay = 1000;
  private initialConnectionTimeout = 5000;
  private isConnecting = false;

  constructor() {
    this.connect = this.connect.bind(this);
  }

  connect() {
    if (
      this.ws?.readyState === WebSocket.OPEN ||
      this.ws?.readyState === WebSocket.CONNECTING
    ) {
      console.log(
        `WebSocket already ${
          this.ws.readyState === WebSocket.CONNECTING ? 'connecting' : 'connected'
        }`
      );
      return;
    }

    if (this.isConnecting) {
      console.log('Connection attempt already in progress');
      return;
    }

    let isDisconnectRequested = false;

    this.isConnecting = true;
    console.log('Attempting to connect to WebSocket server...');

    try {
      const wsUrl = getWebSocketUrl();
      console.log(`Connecting to ${wsUrl}`);

      this.ws = new WebSocket(wsUrl);
      this.ws.binaryType = 'blob';

      const connectionTimeout = setTimeout(() => {
        if (this.ws && this.ws.readyState !== WebSocket.OPEN) {
          console.log('Connection attempt timed out');
          this.cleanupConnection();
          if (!isDisconnectRequested) {
            this.handleReconnect();
          }
        }
      }, this.initialConnectionTimeout);

      this.ws.onopen = () => {
        if (isDisconnectRequested) {
          console.log('Connection established but disconnect was requested, closing...');
          this.cleanupConnection();
          return;
        }

        console.log(
          `WebSocket connection established successfully (State: ${this.ws?.readyState})`
        );
        clearTimeout(connectionTimeout);
        this.isConnecting = false;
        this.reconnectAttempts = 0;
        this.reconnectDelay = 1000;
      };

      this.ws.onclose = (event) => {
        clearTimeout(connectionTimeout);
        console.log(
          `WebSocket disconnected - Code: ${event.code}, Reason: ${event.reason}, Clean: ${event.wasClean}`
        );
        this.cleanupConnection();

        if (!isDisconnectRequested && event.code !== 1000) {
          this.handleReconnect();
        }
      };

      this.ws.onerror = (error) => {
        console.error('WebSocket error occurred:', {
          error,
          readyState: this.ws?.readyState,
          connecting: this.isConnecting,
          attempts: this.reconnectAttempts,
        });
        clearTimeout(connectionTimeout);
        this.isConnecting = false;
      };

      this.ws.onmessage = this.handleMessage.bind(this);

    } catch (error) {
      console.error('Error creating WebSocket connection:', error);
      this.cleanupConnection();
      if (!isDisconnectRequested) {
        this.handleReconnect();
      }
    }

    const originalDisconnect = this.disconnect;
    this.disconnect = () => {
      isDisconnectRequested = true;
      originalDisconnect.call(this);
    };
  }

  private cleanupConnection() {
    if (this.ws) {
      const currentState = this.ws.readyState;
      try {
        this.ws.onopen = null;
        this.ws.onclose = null;
        this.ws.onerror = null;
        this.ws.onmessage = null;

        if (currentState !== WebSocket.CLOSED && currentState !== WebSocket.CLOSING) {
          this.ws.close(1000, 'Normal closure');
        }
      } catch (error) {
        console.error('Error cleaning up WebSocket connection:', error);
      }
    }
    this.ws = null;
    this.isConnecting = false;
  }

  private handleReconnect() {
    if (this.reconnectAttempts < this.maxReconnectAttempts) {
      console.log(
        `Attempting to reconnect (${this.reconnectAttempts + 1}/${this.maxReconnectAttempts})...`
      );
      setTimeout(() => {
        this.reconnectAttempts++;
        this.reconnectDelay = Math.min(this.reconnectDelay * 2, 30000);
        this.connect();
      }, this.reconnectDelay);
    } else {
      console.error('Max reconnection attempts reached. Please refresh the page.');
    }
  }

  disconnect() {
    console.log('Disconnecting WebSocket...');
    this.reconnectAttempts = this.maxReconnectAttempts;
    this.cleanupConnection();
  }

  addMessageHandler(handler: (message: unknown) => void) {
    this.messageHandlers.push(handler);
  }

  removeMessageHandler(handler: (message: unknown) => void) {
    const index = this.messageHandlers.indexOf(handler);
    if (index !== -1) {
      this.messageHandlers.splice(index, 1);
    }
  }

  /**
   * Future-proof helper that matches the backend expected payload:
   * unified_server.py reads: data["message"] and data["selected_cells"].
   */
  sendUserInput(message: string, selectedCells: string, path: string | null = null) {
    const payload: Message = {
      type: 'user_input',
      message,
      selected_cells: selectedCells,
      path,
      timestamp: new Date().toISOString(),
    };
    this.send(payload);
  }

  send(message: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(message));
    } else {
      console.error('WebSocket is not connected');
    }
  }

  handleMessage(event: MessageEvent) {
    try {
      const data = JSON.parse(event.data);
      this.messageHandlers.forEach(handler => handler(data));
    } catch (error) {
      console.error('Error parsing WebSocket message:', error);
    }
  }
}

export const websocketService = new WebSocketService();
